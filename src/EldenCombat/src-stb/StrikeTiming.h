#pragma once

#include "AttackDamage.h"
#include "EldenAttackMotion.h"
#include "EldenCombo.h"
#include "EldenControls.h"

#include <atomic>
#include <limits>
#include <optional>

namespace StrikeTiming
{
	// Before correcting the baked stretch, without the built-in STB bonus.
	inline std::atomic<float> soloRate{};

	struct Clip
	{
		unsigned hits{};
		unsigned swings{};
		float input{};
		float speed{};
		float distance{ std::numeric_limits<float>::max() };
	};

	// Read one OAR replacement, never sum the clips blended by the graph.
	// The nearest HitFrame identifies the strike even during a quick/charged transition.
	inline Clip Read(RE::PlayerCharacter* player, bool jump, bool atSwing)
	{
		Clip best;
		RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
		if (!player->GetAnimationGraphManager(manager) || !manager)
			return best;
		const RE::BSSpinLockGuard lock(manager->updateLock);
		const auto root = EldenAttackMotion::ActiveBehavior(*manager);
		if (!root)
			return best;
		for (const auto& node : *root->activeNodes) {
			const auto clip = EldenAttackMotion::Clip(node);
			if (!clip || EldenAttackMotion::NodeFlags(node)[7])
				continue;
			const std::string_view name = clip->name.c_str() ? clip->name.c_str() : "";
			if (jump != (name.starts_with("TSW_JumpAttack") || name.starts_with("STB_JumpAttackLand")))
				continue;
			const auto anim = EldenAttackMotion::Animation(*clip);
			if (!anim)
				continue;
			Clip candidate;
			bool authored = jump;
			const float start = clip->cropStartAmountLocalTime;
			const float end = anim->duration - clip->cropEndAmountLocalTime;
			for (const auto& track : anim->annotationTracks) {
				for (const auto& mark : track.annotations) {
					const auto text = mark.text.c_str();
					if (!text)
						continue;
					const std::string_view tag{ text };
					if (tag == EldenAttackMotion::kRoot)
						authored = true;
					if (mark.time < start || mark.time > end)
						continue;
					const float time = mark.time - start;
					const bool hit = tag == "HitFrame" || tag == "HitFrame.Left";
					const bool swing = tag == "weaponSwing" || tag == "weaponLeftSwing";
					if (hit || swing) {
						candidate.hits += hit;
						candidate.swings += swing;
						if (atSwing == swing)
							candidate.distance = std::min(candidate.distance, std::abs(time - clip->localTime));
					} else if (tag == "AttackWinStart" || tag == "AttackWinStartLeft") {
						if (candidate.input == 0.f || time < candidate.input)
							candidate.input = time;
					}
				}
			}
			if (authored && candidate.hits && candidate.distance < best.distance) {
				candidate.speed = clip->playbackSpeed;
				best = candidate;
			}
		}
		return best;
	}

	inline AttackDamage::Cycle Measure(RE::PlayerCharacter* player, const EldenCombo::DamageStep& step,
		const AttackDamage::Windows& windows, const Clip& clip, bool power, bool jump, float fraction)
	{
		AttackDamage::Cycle cycle{ clip.hits, clip.input };
		cycle.swings = clip.swings;
		if (jump) {
			// Air and landing are alternatives on one timeline, including a partial landing after a miss.
			cycle.window = windows.landing[power];
			cycle.reference = windows.jump[power];
		} else if (step.sprint) {
			cycle.Sprint(windows, power, step.kind == EldenCombo::Kind::kPaired, step.firstStepScale);
		} else if (power) {
			cycle.Heavy(windows, step.step, EldenCombo::PairedType(player) >= 0, fraction, step.holdWindow);
		} else {
			// Use actual playback so restoring the standing clip's authored
			// cadence does not also increase the paired series' DPS.
			const float solo = soloRate.load();
			const float rate = clip.speed > 0.01f && solo > 0.01f ? clip.speed / solo : 1.f;
			cycle.Light(windows, step.finisher, step.kind == EldenCombo::Kind::kPaired, rate);
		}
		return cycle;
	}

	inline std::optional<AttackDamage::Strike> Resolve(RE::PlayerCharacter* player, const RE::BGSAttackData* attack, bool atSwing = false)
	{
		const auto airborne = EldenControls::CurrentJumpDamage();
		// The jump controller uses attackPowerStartForward for the engine cost.
		// Resolve this before ground combo state, the previous strike cache and
		// active nodes (which can be unavailable at the air/landing transition).
		if (airborne.active && airborne.power) {
			if (!player || !attack || attack->data.flags.any(RE::AttackData::AttackFlag::kBashAttack) || EldenCombo::Fists(player))
				return std::nullopt;
			return AttackDamage::PowerJump(EldenCombo::PowerDamageTargets().jump, airborne.hits, airborne.swings);
		}
		const auto step = EldenCombo::CurrentDamageStep(player, attack);
		if (!step.attack || !step.moveset)
			return std::nullopt;
		const auto windows = AttackDamage::Find(*step.moveset);
		if (!windows)
			return std::nullopt;
		const bool jump = airborne.active;
		const bool power = step.attack->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack);
		// Freeze on the first wave or contact, when the final clip and charge are known.
		// No actor, graph, clip or HitData pointers survive the call.
		struct Last
		{
			std::uint64_t sequence{};
			AttackDamage::Strike strike{};
		};
		static thread_local Last last;
		if (step.sequence && step.sequence == last.sequence)
			return last.strike;
		const auto clip = Read(player, jump, atSwing);
		if (!clip.hits)
			return std::nullopt;
		const auto& damage = EldenCombo::PowerDamageTargets();
		const float fraction = power && !jump && !step.sprint ? EldenCombo::ChargeFraction(player) : 0.f;
		const float target = jump || !power ? 1.f : step.sprint ? damage.sprint :
			AttackDamage::Power(damage.ground, damage.fullCharge, fraction);
		const auto cycle = Measure(player, step, *windows, clip, power, jump, fraction);
		last = { step.sequence, { step.scale, target, cycle } };
		if (power && step.sprint && !jump)
			last.strike.CoverGroundTaps(*windows, EldenCombo::PairedType(player) >= 0, damage.ground, step.heavyWeights);
		if (EldenCombo::TraceEnabled())
			REX::INFO("EC strike {} {} #{}: step={:.3f} charge={:.0f}% power={:.3f} hits={} window={:.3f} solo={:.3f} pairBase={:.4f} rate={:.3f} perHit={:.4f} floor={:.4f} tapFloor={:.4f}",
				step.sequence, *step.moveset, step.step, step.scale, fraction * 100.f, target, cycle.hits,
				cycle.window, cycle.reference, cycle.pairedBase, cycle.relativeSpeed, last.strike.Scale(), cycle.minimumTotal, last.strike.tapFloor);
		return last.strike;
	}
}
