#pragma once

#include <algorithm>
#include <limits>
#include <string_view>

namespace BackhandGrip
{
	enum class Hand { Other, Ordinary, Backhand, Dagger, Tanto };

	inline bool Reversed(Hand hand)
	{
		return hand == Hand::Backhand || hand == Hand::Tanto;
	}

	struct Loadout
	{
		Hand right;
		Hand left;

		bool DaggerPower() const
		{
			return (right == Hand::Tanto && left == Hand::Dagger) ||
				(right == Hand::Dagger && left == Hand::Tanto);
		}

		// In a mixed pair either hand may initiate a normal attack. Keep the
		// blade forward between attacks instead of anticipating the next input.
		bool AtRest() const
		{
			if (right == Hand::Other)
				return Reversed(left);
			return Reversed(right) && (left == Hand::Other || Reversed(left));
		}
	};

	inline bool Contains(std::string_view text, std::string_view part)
	{
		const auto lower = [](char c) { return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : int(c); };
		return std::search(text.begin(), text.end(), part.begin(), part.end(),
			[&](char a, char b) { return lower(a) == lower(b); }) != text.end();
	}

	struct Frame
	{
		Loadout hands;
		bool reverse{ hands.AtRest() };
		float newest{ std::numeric_limits<float>::max() };

		// The incoming attack has the smallest elapsed time during a blend.
		// DW_ShieldAdjustment is active even in idle and never selects a grip.
		void Consider(std::string_view slot, std::string_view binding, float elapsed)
		{
			if (elapsed >= newest)
				return;
			auto file = slot.empty() ? binding : slot;
			file.remove_prefix(file.find_last_of("/\\") + 1);
			if (!Contains(file, "attack"))
				return;

			newest = elapsed;
			// Prefer the actual OAR replacement. If the graph only exposes the
			// vanilla file name, use the same hand conditions as the OAR sets.
			if (hands.DaggerPower() && (Contains(file, "Power") || Contains(file, "Heavy"))) {
				reverse = false;
			} else if (Contains(binding, "OpenAnimationReplacer")) {
				reverse = Contains(binding, "DLC BackhandBlade ");
			} else if (Contains(file, "DW1HM1HM_PowerAttack") || Contains(file, "1HMLeftHand_AttackForwardSprint")) {
				reverse = Reversed(hands.right) && Reversed(hands.left);
			} else if (Contains(file, "DW") && Contains(file, "_AttackRight")) {
				reverse = Reversed(hands.left);
			} else {
				reverse = Reversed(hands.right) && (Contains(file.substr(0, 4), "1HM_") || Contains(file, "JumpAttack"));
			}
		}
	};
}
