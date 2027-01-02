#pragma once

#include "Inertialization.h"
#include "EldenControls.h"

#include <array>
#include <atomic>
#include <mutex>

namespace PoseSmoothing
{
	using Nodes = RE::BSTArray<RE::BShkbAnimationGraph::BoneNodeEntry>;
	using Pose = RE::hkQsTransform;
	using Phase = Inertia::Phase;
	constexpr int kMaxBones = 512;

	struct History
	{
		const RE::hkaSkeleton* skeleton{};
		const RE::BSFadeNode* root{};
		std::array<int, Inertia::Smoother::kMaxJoints> bones{};
		int count{};
		Inertia::Smoother smoother;
		float dt{};
		bool consumed{};

		void Bind(const RE::hkaSkeleton* rig, const RE::BSFadeNode* model)
		{
			*this = {};
			skeleton = rig;
			root = model;
			for (int i = 0; i < rig->bones.size() && count < static_cast<int>(bones.size()); ++i) {
				const auto name = rig->bones[i].name.c_str();
				if (name && Inertia::UpperBody(name))
					bones[count++] = i;
			}
		}
	};

	inline std::atomic<const Nodes*> playerNodes{};
	inline std::mutex lock;
	inline History history;
	inline bool enabled{};
	inline bool trace{};
	inline float seconds{};

	inline void Reset()
	{
		std::scoped_lock guard(lock);
		playerNodes.store(nullptr);
		history = {};
	}

	// Publish only the active third-person graph. Do not query graph variables
	// or take the graph manager's lock inside the animation job.
	inline void Frame(RE::PlayerCharacter* player, float dt)
	{
		if (!enabled)
			return;
		auto camera = RE::PlayerCamera::GetSingleton();
		if (!(dt > 0.f && dt <= 0.05f) || !camera || !camera->IsInThirdPerson() ||
		    player->GetWeaponState() != RE::WEAPON_STATE::kDrawn || player->IsInKillMove() ||
		    player->IsDead() || player->IsStaggered() || player->IsOnMount() || player->IsSwimming() ||
		    player->IsInRagdollState()) {
			if (playerNodes.load())
				Reset();
			return;
		}
		RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
		if (!player->GetAnimationGraphManager(manager) || !manager)
			return Reset();
		const auto firstPerson = player->Get3D(true);
		const RE::BSSpinLockGuard graphGuard(manager->updateLock);
		const auto graph = manager->activeGraph < manager->graphs.size() ? manager->graphs[manager->activeGraph].get() : nullptr;
		if (!graph || graph->holder != player || !graph->rootNode ||
		    static_cast<const void*>(graph->rootNode) == firstPerson || !graph->characterInstance.setup)
			return Reset();
		const auto rig = graph->characterInstance.setup->animationSkeleton.get();
		if (!rig || rig->bones.size() <= 0 || rig->bones.size() > kMaxBones)
			return Reset();
		std::scoped_lock guard(lock);
		if (playerNodes.load() != &graph->boneNodes || history.skeleton != rig || history.root != graph->rootNode ||
		    !history.consumed)
			history.Bind(rig, graph->rootNode);
		history.dt = dt;
		history.consumed = false;
		playerNodes.store(&graph->boneNodes);
	}

	inline Phase CurrentPhase(const RE::PlayerCharacter* player)
	{
		using State = RE::ATTACK_STATE_ENUM;
		const auto state = player->GetAttackState();
		if (state >= State::kBash)
			return Phase::Other;
		if (state == State::kSwing || state == State::kHit)
			return Phase::Contact;
		if (EldenControls::JumpAttacking())
			return EldenControls::JumpLanding() ? Phase::Landing : Phase::Air;
		if (state == State::kDraw)
			return Phase::Draw;
		return state == State::kNone ? Phase::Idle : Phase::Recovery;
	}

	inline const Pose* Filter(const Pose* pose, Nodes* nodes, int count)
	{
		std::scoped_lock guard(lock);
		if (nodes != playerNodes.load() || history.consumed || !pose || count <= 0 ||
		    count > kMaxBones || count > static_cast<int>(nodes->size()))
			return pose;
		history.consumed = true;
		const auto player = RE::PlayerCharacter::GetSingleton();
		if (!player || !history.count || history.bones[history.count - 1] >= count) {
			history.smoother = {};
			return pose;
		}
		std::array<Inertia::Quat, Inertia::Smoother::kMaxJoints> raw;
		for (int k = 0; k < history.count; ++k) {
			const auto& q = pose[history.bones[k]].rotation.vec.quad.m128_f32;
			raw[k] = { q[0], q[1], q[2], q[3] };
		}
		if (!history.smoother.Step(std::span(raw).first(history.count), CurrentPhase(player), history.dt, seconds))
			return pose;
		// SyncSceneGraphs only reads this temporary copy. Never feed filtered
		// transforms back into Havok's pose, IK or motion extraction.
		thread_local std::array<Pose, kMaxBones> scratch;
		std::copy_n(pose, count, scratch.begin());
		for (int k = 0; k < history.count; ++k) {
			const auto& r = history.smoother.joints[k].last;
			scratch[history.bones[k]].rotation.vec.quad = _mm_setr_ps(r.x, r.y, r.z, r.w);
		}
		if (trace) {
			trace = false;
			REX::INFO("EC inertia: first correction, {} joints, {} bones", history.count, count);
		}
		return scratch.data();
	}

	struct Sync
	{
		static void Run(const Pose* pose, Nodes* nodes, int count)
		{
			if (nodes && nodes == playerNodes.load(std::memory_order_acquire))
				pose = Filter(pose, nodes, count);
			next(pose, nodes, count);
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	inline void Install(float ms, bool log)
	{
		if (!(ms > 0.f && std::isfinite(ms)))
			return;
		// Skyrim SE 1.5.97: hkbCharacter::poseLocal, &graph->boneNodes, numAnimBones.
		const auto site = REL::ID(62625).address() + 0xAD;
		std::int32_t displacement{};
		std::memcpy(&displacement, reinterpret_cast<const void*>(site + 1), sizeof(displacement));
		if (*reinterpret_cast<const std::uint8_t*>(site) != 0xE8 || site + 5 + displacement != REL::ID(62933).address()) {
			REX::WARN("EC inertia disabled: unexpected SyncSceneGraphs call");
			return;
		}
		seconds = std::clamp(ms, 35.f, 120.f) * 0.001f;
		trace = log;
		Sync::next = REL::GetTrampoline().write_call<5>(site, Sync::Run);
		enabled = true;
		REX::INFO("EC inertia: upper body, {:.0f} ms", seconds * 1000.f);
	}
}
