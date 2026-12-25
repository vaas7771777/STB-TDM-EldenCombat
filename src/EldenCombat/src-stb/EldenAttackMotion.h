#pragma once

#include <array>
#include <bit>
#include <optional>

namespace EldenAttackMotion
{
	inline constexpr std::string_view kRoot = "STB_EC_RootMotion";
	inline constexpr std::string_view kMove = "STB_EC_MoveCancel";

	inline const RE::hkbClipGenerator* Clip(const RE::hkbNodeInfo& a_info)
	{
		static const auto vtable = RE::VTABLE_hkbClipGenerator[0].address();
		const auto node = a_info.nodeClone ? a_info.nodeClone : a_info.nodeTemplate;
		return node && *reinterpret_cast<const std::uintptr_t*>(node) == vtable ?
		    static_cast<const RE::hkbClipGenerator*>(node) : nullptr;
	}

	inline const RE::hkaAnimation* Animation(const RE::hkbClipGenerator& a_clip)
	{
		const auto control = a_clip.animationControl.get();
		return control && control->binding ? control->binding->animation.get() : nullptr;
	}

	inline std::optional<float> Marker(const RE::hkbClipGenerator& a_clip, std::string_view a_name)
	{
		if (const auto animation = Animation(a_clip)) {
			for (const auto& track : animation->annotationTracks) {
				for (const auto& annotation : track.annotations) {
					if (const auto text = annotation.text.c_str(); text && a_name == text) {
						return annotation.time;
					}
				}
			}
		}
		return std::nullopt;
	}

	// В CommonLib порта эти флаги SE 1.5.97 входят в поле unk80.
	// Именованные смещения 84/87 сверены с закреплённой CommonLib STB.
	inline auto NodeFlags(const RE::hkbNodeInfo& a_info)
	{
		static_assert(offsetof(RE::hkbNodeInfo, unk80) == 0x80);
		return std::bit_cast<std::array<std::uint8_t, 8>>(a_info.unk80);
	}

	inline const RE::hkbBehaviorGraph* ActiveBehavior(const RE::BSAnimationGraphManager& a_manager)
	{
		if (a_manager.activeGraph >= a_manager.graphs.size()) {
			return nullptr;
		}
		const auto graph = a_manager.graphs[a_manager.activeGraph].get();
		const auto root = graph ? graph->behaviorGraph : nullptr;
		return root && root->activeNodes ? root : nullptr;
	}

	inline const RE::hkbClipGenerator* FindAttackWindowClip(const RE::hkbBehaviorGraph& a_root)
	{
		const RE::hkbClipGenerator* best = nullptr;
		float closest = 0.0f;
		for (const auto& info : *a_root.activeNodes) {
			const auto clip = Clip(info);
			const auto owner = info.behavior ? info.behavior : &a_root;
			if (!clip || !clip->triggers || !owner->data || !owner->data->stringData) {
				continue;
			}
			const auto& names = owner->data->stringData->eventNames;
			for (const auto& trigger : clip->triggers->triggers) {
				const auto id = trigger.event.id;
				if (id < 0 || static_cast<std::size_t>(id) >= names.size() || !names[id].c_str() ||
				    _stricmp(names[id].c_str(), "AttackWinStart") != 0) {
					continue;
				}
				float time = trigger.localTime;
				if (trigger.relativeToEndOfClip) {
					const auto control = clip->animationControl.get();
					if (!control || !control->binding) {
						continue;
					}
					const auto animation = Animation(*clip);
					const float duration = animation ? animation->duration : 0.01333f;
					time += std::max(duration - control->cropEndAmountLocalTime - control->cropStartAmountLocalTime, 0.0f);
				}
				const float since = clip->localTime - time;
				if (since >= 0.0f && (!best || since < closest)) {
					best = clip;
					closest = since;
				}
			}
		}
		return best;
	}

	inline bool HasAuthoredMotion(RE::Actor* a_actor)
	{
		RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
		if (!a_actor || !a_actor->IsPlayerRef() || !a_actor->GetAnimationGraphManager(manager) || !manager) {
			return false;
		}
		const RE::BSSpinLockGuard lock(manager->updateLock);
		if (const auto root = ActiveBehavior(*manager)) {
			for (const auto& info : *root->activeNodes) {
				if (const auto clip = Clip(info); clip && !NodeFlags(info)[7] && Marker(*clip, kRoot)) {
					return true;
				}
			}
		}
		return false;
	}

	inline bool CanMoveOut(RE::Actor* a_actor)
	{
		RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
		if (!a_actor || !a_actor->IsPlayerRef() || !a_actor->GetAnimationGraphManager(manager) || !manager) {
			return true;
		}
		const RE::BSSpinLockGuard lock(manager->updateLock);
		const auto root = ActiveBehavior(*manager);
		if (!root) {
			return true;
		}

		bool marked = false;
		for (const auto& info : *root->activeNodes) {
			const auto flags = NodeFlags(info);
			const auto clip = Clip(info);
			if (!clip || flags[4] || flags[7]) {
				continue;
			}
			if (const auto cancel = Marker(*clip, kMove)) {
				marked = true;
				if (clip->localTime < *cancel) {
					return false;
				}
			}
		}
		// В смешивании триггер окна может принадлежать предыдущему клипу.
		if (!marked) {
			if (const auto clip = FindAttackWindowClip(*root)) {
				if (const auto cancel = Marker(*clip, kMove)) {
					return clip->localTime >= *cancel;
				}
			}
		}
		return true;
	}
}
