#pragma once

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
		float pairedBudget, singleCost;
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

	// All windows are measured in animation time, up to the next attack input.
	// An unrelated speed buff affects the reference and the strike equally.
	struct Cycle
	{
		unsigned hits{ 1 };
		float window{};
		float reference{};
		float relativeSpeed{ 1.0f };
		unsigned swings{ 1 };

		void Light(const Windows& windows, bool finish, bool paired, float rate)
		{
			reference = finish ? windows.finish : windows.light;
			if (paired && hits > 1) {
				relativeSpeed = rate;
				// Single contacts in a paired series keep full damage. Deduct them
				// from the cycle budget at the measured speed (tools/attack_windows.py).
				const float correction = windows.pairedBudget - windows.singleCost * rate;
				if (correction > 0.f)
					reference /= correction;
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
			if (hits < 2)
				return 1.0f;
			const float ratio = reference > 0.f && relativeSpeed > 0.f ? window / (reference * relativeSpeed) : 1.f;
			return (std::isfinite(ratio) && ratio > 0.0f ? ratio : 1.0f) / static_cast<float>(hits);
		}
	};

	inline float Power(float quick, float full, float fraction)
	{
		return std::lerp(quick, full, std::clamp(fraction, 0.0f, 1.0f));
	}

	struct Strike
	{
		float step{ 1.0f };
		float power{ 1.0f };
		Cycle cycle;
		bool jumpPower{};

		// Remove only the base power multiplier already applied to this component.
		// Keep weapon stats, skill bonuses, crits, target perks and resistances.
		float Scale(float applied = 1.0f) const
		{
			return step * power * cycle.Share() / (applied > 0.0f ? applied : 1.0f);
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
