#include "../src/EldenCombat/src-elden/BackhandGrip.h"

#include <cassert>
#include <filesystem>
#include <iostream>

using namespace BackhandGrip;
using enum BackhandGrip::Hand;
namespace fs = std::filesystem;

int main(int argc, char** argv)
{
	constexpr Loadout right{ Tanto, Empty };
	constexpr Loadout left{ Empty, Tanto };
	constexpr Loadout both{ Tanto, Tanto };
	constexpr Loadout shield{ Tanto, Shield };
	constexpr Loadout tantoRight{ Tanto, Other };
	constexpr Loadout tantoLeft{ Other, Tanto };
	for (auto r : { Empty, Shield, Tanto, Other }) {
		for (auto l : { Empty, Shield, Tanto, Other }) {
			const Loadout loadout{ r, l };
			const bool hasTanto = r == Tanto || l == Tanto;
			const bool allowed = hasTanto && r != Other && l != Other;
			assert(loadout.AllowsReverse() == allowed);
			assert(loadout.UseStandardSet() == (hasTanto && !allowed));
			assert(Frame{ loadout }.reverse == allowed);
		}
	}
	for (auto hands : { tantoRight, tantoLeft }) {
		Frame attack{ hands };
		attack.Consider("1HM_AttackPower.hkx", "OpenAnimationReplacer/Dagger Heavy2 Charge/1HM_AttackPower.hkx", .4f);
		assert(!attack.reverse);
		attack.Consider("1HM_AttackPower.hkx", "", .1f);
		assert(!attack.reverse);
	}

	// The same vanilla slot is used by two tantos and by a tanto + dagger.
	constexpr auto pair = "Animations\\DW1HM1HM_PowerAttack.hkx";
	constexpr auto strike = "Animations\\1HM_AttackRight.hkx";
	constexpr auto offhand = "Animations\\DWRunBack_AttackRight.hkx";
	constexpr auto normal = "openanimationreplacer/STB Universal Retarget - Dual Daggers/Dagger Paired1/DW1HM1HM_PowerAttack.hkx";
	for (auto hands : { tantoRight, tantoLeft, both }) {
		Frame frame{ hands };
		frame.Consider(pair, "", .2f);
		assert(frame.reverse == hands.AllowsReverse());
		frame.Consider("DW_ShieldAdjustment.hkx", "OpenAnimationReplacer/DLC BackhandBlade Left Attachment/DW_ShieldAdjustment.hkx", 0.f);
		assert(frame.reverse == hands.AllowsReverse());
		frame.Consider(pair, normal, .1f);
		assert(!frame.reverse);
	}
	Frame intoPair{ right };
	intoPair.Consider(strike, "", .6f);
	assert(intoPair.reverse);
	intoPair.Consider(pair, normal, .01f);
	assert(!intoPair.reverse);
	Frame intoLeft{ left };
	intoLeft.Consider(offhand, "", .02f);
	intoLeft.Consider(pair, normal, .8f);
	assert(intoLeft.reverse);
	Frame special{ both };
	special.Consider("DW1HM1HM_SpecialAttackPower.hkx", "", 0.f);
	assert(!special.reverse);

	// Check every shipped attack with a live OAR path and with just its graph slot.
	const fs::path root = argc > 1 ? argv[1] : "mods/Elden Combat/meshes/actors/character/animations/OpenAnimationReplacer";
	unsigned count = 0;
	for (const auto& file : fs::recursive_directory_iterator(root / "STB Elden Combat")) {
		const auto& path = file.path();
		if (path.extension() != ".hkx")
			continue;
		const auto action = path.lexically_relative(root / "STB Elden Combat").begin()->string();
		if (!action.starts_with("DLC BackhandBlade ") || action.ends_with("Left Attachment"))
			continue;
		const auto slot = path.filename().string();
		const auto binding = path.generic_string();
		const bool isLeft = action.starts_with("DLC BackhandBlade Left");
		const bool paired = slot == "DW1HM1HM_PowerAttack.hkx" || slot == "1HMLeftHand_AttackForwardSprint.hkx";
		for (auto hands : { tantoRight, tantoLeft }) {
			Frame mixed{ hands };
			mixed.Consider(slot, "", 0.f);
			assert(!mixed.reverse);
			// A previous backhand clip may still be fading out after a weapon swap.
			mixed.Consider(slot, binding, 0.f);
			assert(!mixed.reverse);
		}
		for (auto hands : { right, left, both, shield }) {
			Frame fallback{ hands };
			fallback.Consider(slot, "", 0.f);
			assert(fallback.reverse == ((hands.right == Tanto && hands.left == Tanto) ||
				(!paired && (isLeft ? hands.left : hands.right) == Tanto)));
		}
		Frame resolved{ both };
		resolved.Consider(slot, binding, 0.f);
		assert(resolved.reverse);
		++count;
	}
	assert(count == 332);
	std::cout << count << " Backhand Blade clips checked, including both mixed hand orders.\n";
}
