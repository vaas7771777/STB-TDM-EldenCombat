#pragma once

namespace BackhandScabbard
{
	// The test blade has reversed weapon geometry, while its detached scabbard
	// uses the ordinary sheath transform. Turn the visible blade back inside
	// the scabbard only when the model is actually attached to a sheath node.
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
			if (!model || _stricmp(model, "STB\\ERDLC\\TestBackhandBlade.nif") != 0 || !part.partClone)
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
			for (const auto name : { "Material.000001_sheath_dae.dds", "Material.000001_sheath_dae.dds_1", "Material.000001_sheath_dae.dds_2" }) {
				const auto shape = part.partClone->GetObjectByName(RE::BSFixedString(name));
				if (!shape || (shape->local.rotate.entry[1][1] < 0.f) == drawn)
					continue;
				for (auto axis : { 1, 2 })
					for (auto& value : shape->local.rotate.entry[axis])
						value = -value;
				shape->local.translate.y = -shape->local.translate.y;
				shape->local.translate.z = -shape->local.translate.z;
				RE::NiUpdateData update{};
				shape->Update(update);
			}
		}
	}
}
