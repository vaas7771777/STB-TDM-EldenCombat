#pragma once

#include "AttackSpeed.h"

#include <algorithm>
#include <cmath>
#include <string_view>

namespace AttackDamage
{
	struct Windows
	{
		std::string_view name;
		float light, finish;
		float quick[2], charged[2], sprint[2], jump[2], landing[2];
		float multiCharged[2], dualMultiCharged[2];
		float pairedBase, firstLight;
		AttackSpeed::PairTiming timing;
		// Local input windows. A single contact has no cadence correction.
		float multiQuick[2]{}, dualMultiQuick[2]{};
	};

	inline constexpr Windows references[]{
#include "AttackWindows.inc"
	};

	inline const Windows* Find(std::string_view name)
	{
		for (const auto& reference : references)
			if (reference.name == name)
				return &reference;
		return nullptr;
	}

	inline constexpr float kDefaultPairedDamage = 1.20f;

	// A paired sprint uses the same slot but is not a numbered combo step.
	inline float ComboStep(float weight, bool paired, bool sprint, float pairedDamage)
	{
		if (sprint)
			return 1.f;
		return paired ? weight * pairedDamage : weight;
	}

	// All windows are measured in animation time, up to the next attack input.
	// An unrelated speed buff affects the reference and the strike equally.
	struct Cycle
	{
		unsigned hits{ 1 };
		float window{};
		float reference{};
		float relativeSpeed{ 1.0f };
		unsigned swings{ 1 };
		float pairedBase{};
		float minimumTotal{};

		void Sprint(const Windows& windows, bool power, bool paired, float firstStep)
		{
			reference = windows.sprint[power];
			if (power) {
				// Strike::Scale applies SprintPowerDamage once. Short multi-hit
				// clips must still distribute that full amount across the contacts.
				minimumTotal = 1.f;
				return;
			}
			// Compare the whole button press, even if the two clips have different
			// hit counts. Keep a stronger sprint and never advance the combo here.
			const float first = paired && windows.pairedBase > 0.f ?
				windows.pairedBase / windows.timing.series : windows.firstLight;
			minimumTotal = firstStep * first;
		}

		void Light(const Windows& windows, bool finish, bool paired, float rate)
		{
			if (paired && windows.pairedBase > 0.f) {
				// The longer final recovery was already counted in the full cycle.
				// Repricing individual steps here would undo combo progression.
				pairedBase = windows.pairedBase;
				relativeSpeed = std::isfinite(rate) && rate > 0.f ? rate : 1.f;
			} else {
				reference = finish ? windows.finish : windows.light;
			}
		}

		void Heavy(const Windows& windows, int step, bool dual, float fraction, float hold)
		{
			const auto i = std::clamp(step - 1, 0, 1);
			// Compare against the same charge state. Charging itself already has
			// a damage bonus, so remove the hold interval from both full clips.
			if (fraction >= 1.f) {
				window -= hold;
				reference = windows.charged[i];
				return;
			}
			reference = windows.quick[i];
			const float full = (dual ? windows.dualMultiCharged : windows.multiCharged)[i];
			if (hits > 1 && fraction > 0.f && full > hold) {
				// Partial release uses the quick animation. Approach the full clip's
				// cadence continuously, avoiding a damage drop at the clip switch.
				window = std::lerp(window, full - hold, fraction);
				reference = std::lerp(reference, windows.charged[i], fraction);
			}
		}

		float Share() const
		{
			if (pairedBase > 0.f)
				return pairedBase / (relativeSpeed * static_cast<float>(std::max(1u, hits)));
			const float ratio = hits > 1 && reference > 0.f && relativeSpeed > 0.f ? window / (reference * relativeSpeed) : 1.f;
			const float total = std::isfinite(ratio) && ratio > 0.f ? ratio : 1.f;
			return std::max(total, minimumTotal) / static_cast<float>(std::max(1u, hits));
		}
	};

	inline float Power(float quick, float full, float fraction)
	{
		return std::lerp(quick, full, std::clamp(fraction, 0.0f, 1.0f));
	}

	// Replace one multiplication only if that specific perk actually ran.
	// Preview uses a neutral target and no combo, contact or resistance data.
	inline float BoundPreview(float before, float after, float applied, float target)
	{
		if (before == after || applied <= 0.f || !std::isfinite(before) ||
			std::abs(after - before * applied) > .00001f * std::max(1.f, std::abs(after)))
			return after;
		return before * target;
	}

	struct Strike
	{
		float step{ 1.0f };
		float power{ 1.0f };
		Cycle cycle;
		bool jumpPower{};
		float tapFloor{};

		// Compare complete presses before dividing the budget among sprint
		// contacts. The equipped set may have a separate dual-wield heavy.
		void CoverGroundTaps(const Windows& windows, bool dual, float ground, const float (&weights)[2])
		{
			const auto times = dual ? windows.dualMultiQuick : windows.multiQuick;
			for (int i = 0; i < 2; ++i) {
				const float total = times[i] > 0.f ? times[i] / windows.quick[i] : 1.f;
				tapFloor = std::max(tapFloor, weights[i] * ground * total);
			}
		}

		// Remove only the base power multiplier already applied to this component.
		// Keep weapon stats, skill bonuses, crits, target perks and resistances.
		float Scale(float applied = 1.0f) const
		{
			float scale = step * power * cycle.Share();
			if (tapFloor > 0.f)
				scale = std::max(scale, tapFloor / static_cast<float>(std::max(1u, cycle.hits)));
			return scale / (applied > 0.0f ? applied : 1.0f);
		}

		// STB casts one wave per swing. A swing can contain multiple HitFrames.
		float WaveScale(float applied) const
		{
			return Scale(applied) * static_cast<float>(cycle.hits) / static_cast<float>(std::max(1u, cycle.swings));
		}
	};

	// A power jump has no combo step, charge window or ground recovery bonus.
	// Its air and landing clips share one fixed multiplier per target.
	inline Strike PowerJump(float multiplier, unsigned hits, unsigned swings)
	{
		return { 1.f, multiplier, { std::max(1u, hits), 1.f, 1.f, 1.f, std::max(1u, swings) }, true };
	}
}
