#pragma once

#include "../src-stb/EldenAttackMotion.h"
#include "BackhandGrip.h"
#include "STBWeaponSets.h"

namespace BackhandScabbard
{
	inline BackhandGrip::Hand Equipped(RE::PlayerCharacter* player, bool left)
	{
		const auto object = player->GetEquippedObject(left);
		const auto weapon = object ? object->As<RE::TESObjectWEAP>() : nullptr;
		using Type = RE::WEAPON_TYPE;
		if (!weapon || weapon->GetWeaponType() < Type::kOneHandSword || weapon->GetWeaponType() > Type::kOneHandMace)
			return BackhandGrip::Hand::Other;
		return weapon->HasKeyword(STBWeaponSets::backhand) ? BackhandGrip::Hand::Backhand : BackhandGrip::Hand::Ordinary;
	}

	inline bool ReverseTanto(RE::PlayerCharacter* player)
	{
		BackhandGrip::Frame frame{ { Equipped(player, false), Equipped(player, true) } };
		RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
		if (!player->GetAnimationGraphManager(manager) || !manager)
			return frame.reverse;
		const RE::BSSpinLockGuard lock(manager->updateLock);
		const auto root = EldenAttackMotion::ActiveBehavior(*manager);
		if (!root)
			return frame.reverse;
		const auto setup = manager->graphs[manager->activeGraph]->characterInstance.setup.get();
		const auto strings = setup && setup->data ? setup->data->stringData.get() : nullptr;
		for (const auto& info : *root->activeNodes) {
			const auto clip = EldenAttackMotion::Clip(info);
			if (!clip || clip->atEnd || EldenAttackMotion::NodeFlags(info)[7] || !EldenAttackMotion::Animation(*clip))
				continue;
			const auto slot = clip->animationName.c_str();
			const auto binding = strings && clip->animationBindingIndex < strings->animationNames.size() ?
				strings->animationNames[clip->animationBindingIndex].c_str() : nullptr;
			frame.Consider(slot ? slot : "", binding ? binding : "", clip->localTime);
		}
		return frame.reverse;
	}

	// Change the player's third-person instance only. Keep the detached Scb,
	// inventory meshes and the original NIF untouched. Silver Hand meshes use
	// local Z along the blade, while the other models use local Y.
	inline void Orient(RE::NiAVObject* root, const char* name, int forwardAxis, bool reverse)
	{
		const auto shape = root->GetObjectByName(RE::BSFixedString(name));
		if (!shape || (shape->local.rotate.entry[1][forwardAxis] < 0.f) == reverse)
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
		std::optional<bool> grip;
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
			if (tanto && drawn && !grip.has_value())
				grip = ReverseTanto(a_player);
			const bool reverse = drawn && (!tanto || grip.value_or(false));
			if (tanto && _stricmp(model, "weapons\\silver\\silvertanto.nif") == 0) {
				for (const auto name : { "1stPersonSilverTanto_blade:0", "1stPersonSilverTanto_tsuka:0", "1stPersonSilverTanto_tsuba:0",
					"1stPersonSilverTanto_habaki:0", "EdgeBlood", "EdgeBlood01" })
					Orient(part.partClone.get(), name, 2, reverse);
			} else {
				for (const auto name : { "Material.000001_sheath_dae.dds", "Material.000001_sheath_dae.dds_1", "Material.000001_sheath_dae.dds_2" })
					Orient(part.partClone.get(), name, 1, reverse);
			}
		}
	}
}
