#pragma once

#include <algorithm>
#include <limits>
#include <string_view>

namespace BackhandGrip
{
	enum class Hand { Empty, Shield, Tanto, Other };

	struct Loadout
	{
		Hand right;
		Hand left;

		constexpr bool HasTanto() const
		{
			return right == Hand::Tanto || left == Hand::Tanto;
		}

		// Keep in sync with the "Tanto loadout" OAR preset. The DLC test
		// sword shares keyword 804 but isn't a second tanto.
		constexpr bool AllowsReverse() const
		{
			if (!HasTanto())
				return false;
			const auto partner = right == Hand::Tanto ? left : right;
			return partner == Hand::Empty || partner == Hand::Shield || partner == Hand::Tanto;
		}

		constexpr bool UseStandardSet() const
		{
			return HasTanto() && !AllowsReverse();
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
		bool reverse{ hands.AllowsReverse() };
		float newest{ std::numeric_limits<float>::max() };

		// The incoming attack has the smallest elapsed time during a blend.
		// DW_ShieldAdjustment is active even in idle and never selects a grip.
		void Consider(std::string_view slot, std::string_view binding, float elapsed)
		{
			if (!hands.AllowsReverse() || elapsed >= newest)
				return;
			auto file = slot.empty() ? binding : slot;
			file.remove_prefix(file.find_last_of("/\\") + 1);
			if (!Contains(file, "attack"))
				return;

			newest = elapsed;
			// Prefer the actual OAR replacement. If the graph only exposes the
			// vanilla file name, use the same hand conditions as the OAR sets.
			if (Contains(binding, "OpenAnimationReplacer")) {
				reverse = Contains(binding, "DLC BackhandBlade ");
			} else if (Contains(file, "DW1HM1HM_PowerAttack") || Contains(file, "1HMLeftHand_AttackForwardSprint")) {
				reverse = hands.right == Hand::Tanto && hands.left == Hand::Tanto;
			} else if (Contains(file, "DW") && Contains(file, "_AttackRight")) {
				reverse = hands.left == Hand::Tanto;
			} else {
				reverse = hands.right == Hand::Tanto && (Contains(file.substr(0, 4), "1HM_") || Contains(file, "JumpAttack"));
			}
		}
	};
}
