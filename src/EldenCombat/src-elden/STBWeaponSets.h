#pragma once

#include "BackhandGrip.h"

#include <span>

namespace STBWeaponSets
{
	// Local IDs in STB.esp. Vanilla swords also use models named LongSword.nif.
	// Keep the game weapon type, skill and perks. Only add the existing EC selector
	// at DataLoaded, so OAR and the combo controller see the same weapon class.
	inline constexpr RE::FormID longswords[]{
		0x016DD8, 0x016DDC, 0x016DE0, 0x016DE4, 0x016DE6,  // Daedric, iron, steel, dwarven, silver
		0x016DEA, 0x016DEB, 0x016DED, 0x016E2E, 0x19A9C2,  // ebony, elven, glass, Tullius, stalhrim
	};
	inline constexpr RE::FormID tantos[]{
		0x016DD9, 0x016DE2, 0x016E4B, 0x0153C7, 0x142A9F,  // iron, steel, silver, Silver Hand, Wasp Sting
	};

	inline const RE::BGSKeyword* backhand{};

	inline BackhandGrip::Loadout Hands(RE::PlayerCharacter* player)
	{
		using Type = RE::WEAPON_TYPE;
		using Hand = BackhandGrip::Hand;
		const auto equipped = [player](bool left) {
			const auto object = player->GetEquippedObject(left);
			const auto weapon = object ? object->As<RE::TESObjectWEAP>() : nullptr;
			const auto type = weapon ? weapon->GetWeaponType() : Type::kHandToHandMelee;
			if (type < Type::kOneHandSword || type > Type::kOneHandMace)
				return Hand::Other;
			const bool reverse = backhand && weapon->HasKeyword(backhand);
			if (type == Type::kOneHandDagger)
				return reverse ? Hand::Tanto : Hand::Dagger;
			return reverse ? Hand::Backhand : Hand::Ordinary;
		};
		return { equipped(false), equipped(true) };
	}

	inline RE::BGSKeyword* Bind(RE::TESDataHandler* forms, RE::FormID id, const char* editorID,
		RE::WEAPON_TYPE type, std::span<const RE::FormID> weapons)
	{
		const auto keyword = forms->LookupForm<RE::BGSKeyword>(id, "STB_EldenDLC.esp");
		if (!keyword || !keyword->GetFormEditorID() || _stricmp(keyword->GetFormEditorID(), editorID) != 0) {
			REX::WARN("EC movesets: missing {} in STB_EldenDLC.esp", editorID);
			return nullptr;
		}
		std::size_t count = 0;
		for (const auto local : weapons) {
			const auto weapon = forms->LookupForm<RE::TESObjectWEAP>(local, "STB.esp");
			if (!weapon || weapon->GetWeaponType() != type ||
				(!weapon->HasKeyword(keyword) && !weapon->AddKeyword(keyword))) {
				REX::WARN("EC movesets: skipped STB.esp|{:06X} for {}", local, editorID);
				continue;
			}
			++count;
		}
		REX::INFO("EC movesets: {} {}/{} STB weapons", editorID, count, weapons.size());
		return keyword;
	}

	inline void Install(RE::TESDataHandler* forms)
	{
		Bind(forms, 0x809, "aaMZ_WeapTypeERLightGreatsword1H", RE::WEAPON_TYPE::kOneHandSword, longswords);
		backhand = Bind(forms, 0x804, "aaMZ_WeapTypeERBackhandBlade", RE::WEAPON_TYPE::kOneHandDagger, tantos);
	}
}
