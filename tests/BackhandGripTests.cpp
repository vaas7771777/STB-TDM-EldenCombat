#include "../src/EldenCombat/src-elden/BackhandGrip.h"

#include <cassert>
#include <filesystem>
#include <iostream>

using namespace BackhandGrip;
using enum BackhandGrip::Hand;
namespace fs = std::filesystem;

int main(int argc, char** argv)
{
	constexpr Loadout right{ Backhand, Ordinary };
	constexpr Loadout left{ Ordinary, Backhand };
	constexpr Loadout both{ Backhand, Backhand };
	constexpr Loadout solo{ Backhand, Other };
	assert(!right.AtRest() && !left.AtRest() && solo.AtRest() && both.AtRest());
	constexpr Loadout tantoRight{ Tanto, Dagger };
	constexpr Loadout tantoLeft{ Dagger, Tanto };
	for (auto hands : { tantoRight, tantoLeft }) {
		assert(hands.DaggerPower() && !hands.AtRest());
		Frame attack{ hands };
		attack.Consider("1HM_AttackPower.hkx", "OpenAnimationReplacer/Dagger Heavy2 Charge/1HM_AttackPower.hkx", .4f);
		assert(!attack.reverse);
		attack.Consider("1HM_AttackPower.hkx", "", .1f);
		assert(!attack.reverse);
	}
	for (auto hands : { Loadout{ Tanto, Tanto }, Loadout{ Tanto, Other }, Loadout{ Tanto, Ordinary },
		Loadout{ Backhand, Dagger }, Loadout{ Dagger, Dagger } })
		assert(!hands.DaggerPower());

	// The same vanilla slot is used by two tantos and by a tanto + dagger.
	constexpr auto pair = "Animations\\DW1HM1HM_PowerAttack.hkx";
	constexpr auto strike = "Animations\\1HM_AttackRight.hkx";
	constexpr auto offhand = "Animations\\DWRunBack_AttackRight.hkx";
	constexpr auto normal = "openanimationreplacer/STB Universal Retarget - Dual Daggers/Dagger Paired1/DW1HM1HM_PowerAttack.hkx";
	for (auto hands : { right, left, both }) {
		Frame frame{ hands };
		frame.Consider(pair, "", .2f);
		assert(frame.reverse == hands.AtRest());
		frame.Consider("DW_ShieldAdjustment.hkx", "OpenAnimationReplacer/DLC BackhandBlade Left Attachment/DW_ShieldAdjustment.hkx", 0.f);
		assert(frame.reverse == hands.AtRest());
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
		const bool power = slot.starts_with("1HM_AttackPower") || slot.find("Heavy") != std::string::npos;
		for (auto hands : { tantoRight, tantoLeft }) {
			Frame mixed{ hands };
			mixed.Consider(slot, "", 0.f);
			assert(mixed.reverse == (!power && !paired && (isLeft ? hands.left : hands.right) == Tanto));
		}
		for (auto hands : { right, left, both }) {
			Frame fallback{ hands };
			fallback.Consider(slot, "", 0.f);
			assert(fallback.reverse == (hands.AtRest() || (!paired && (isLeft ? hands.left : hands.right) == Backhand)));
		}
		Frame resolved{ both };
		resolved.Consider(slot, binding, 0.f);
		assert(resolved.reverse);
		++count;
	}
	assert(count == 332);
	std::cout << count << " Backhand Blade clips checked, including both mixed hand orders.\n";
}
