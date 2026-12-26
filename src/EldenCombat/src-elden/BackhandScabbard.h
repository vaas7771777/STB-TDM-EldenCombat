#pragma once

#include "STBWeaponSets.h"

namespace BackhandScabbard
{
	// Change the player's third-person instance only. Keep the detached Scb,
	// inventory meshes and the original NIF untouched. Silver Hand meshes use
	// local Z along the blade, while the other models use local Y.
	inline void Orient(RE::NiAVObject* root, const char* name, int forwardAxis, bool drawn)
	{
		const auto shape = root->GetObjectByName(RE::BSFixedString(name));
		if (!shape || (shape->local.rotate.entry[1][forwardAxis] < 0.f) == drawn)
			return;
		for (auto axis : { 1, 2 })
			for (auto& value : shape->local.rotate.entry[axis])
				value = -value;
		shape->local.translate.y = -shape->local.translate.y;
		shape->local.translate.z = -shape->local.translate.z;
		RE::NiUpdateData update{};
		shape->Update(update);
	}

	inline void Update(RE::PlayerCharacter* a_player)
	{
		if (!a_player)
			return;
		const auto& biped = a_player->GetBiped(false);
		if (!biped)
			return;
		for (const auto& part : biped->objects) {
			const auto weapon = part.item ? part.item->As<RE::TESObjectWEAP>() : nullptr;
			const auto model = weapon ? weapon->GetModel() : nullptr;
			if (!model || !part.partClone)
				continue;
			const bool tanto = STBWeaponSets::backhand && weapon->GetWeaponType() == RE::WEAPON_TYPE::kOneHandDagger &&
				weapon->HasKeyword(STBWeaponSets::backhand);
			if (!tanto && _stricmp(model, "STB\\ERDLC\\TestBackhandBlade.nif") != 0)
				continue;
			bool drawn = a_player->IsWeaponDrawn();
			for (auto node = part.partClone->parent; node; node = node->parent) {
				const auto name = node->name.c_str();
				if (!name)
					continue;
				if (_stricmp(name, "Weapon") == 0 || _stricmp(name, "Shield") == 0) {
					drawn = true;
					break;
				}
				if (_strnicmp(name, "WeaponSword", 11) == 0 || _strnicmp(name, "WeaponBack", 10) == 0 ||
					_strnicmp(name, "WeaponDagger", 12) == 0) {
					drawn = false;
					break;
				}
			}
			if (tanto && _stricmp(model, "weapons\\silver\\silvertanto.nif") == 0) {
				for (const auto name : { "1stPersonSilverTanto_blade:0", "1stPersonSilverTanto_tsuka:0", "1stPersonSilverTanto_tsuba:0",
					"1stPersonSilverTanto_habaki:0", "EdgeBlood", "EdgeBlood01" })
					Orient(part.partClone.get(), name, 2, drawn);
			} else {
				for (const auto name : { "Material.000001_sheath_dae.dds", "Material.000001_sheath_dae.dds_1", "Material.000001_sheath_dae.dds_2" })
					Orient(part.partClone.get(), name, 1, drawn);
			}
		}
	}
}
