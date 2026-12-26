#pragma once

#include "StrikeTiming.h"

#include <RE/C/ChainExplosion.h>
#include <array>
#include <bit>
#include <mutex>
#include <unordered_map>
#include <utility>

namespace WeaponMagic
{
	// SE 1.5.97 applies ENCH before building HitData. STB casts the blessing later,
	// from OnWeaponHit. Scope each synchronous delivery to this player and target.
	struct Contact
	{
		RE::Actor* attacker{};
		RE::Actor* target{};
		RE::MagicItem* enchantment{};
		AttackDamage::Strike strike{};
		bool power{};
	};

	struct Scope
	{
		Contact contact{};
		static inline thread_local const Contact* current{};
		const Contact* previous{ std::exchange(current, &contact) };
		~Scope() { current = previous; }
	};

	struct PowerEntry
	{
		RE::BGSPerk* perk{};
		RE::BGSEntryPointPerkEntry* entry{};
		float factor{ 1.f };

		void Load(RE::BGSPerk* source)
		{
			if (!source)
				return;
			for (const auto raw : source->perkEntries) {
				const auto point = skyrim_cast<RE::BGSEntryPointPerkEntry*>(raw);
				if (!point || !point->IsEntryPoint(RE::BGSEntryPoint::ENTRY_POINT::kModSpellMagnitude) ||
					point->entryData.function != RE::BGSEntryPointPerkEntry::Function::kMultiplyValue || point->entryData.numArgs != 3)
					continue;
				const auto value = skyrim_cast<RE::BGSEntryPointFunctionDataOneValue*>(point->functionData);
				if (!value || value->data <= 0.f)
					continue;
				for (const auto& tab : point->conditions) {
					for (auto* filter = tab.head; filter; filter = filter->next) {
						if (filter->data.functionData.function == RE::FUNCTION_DATA::FunctionID::kIsPowerAttacking) {
							*this = { source, point, value->data };
							return;
						}
					}
				}
			}
		}

		float Applied(const Contact& hit, RE::MagicItem* spell) const
		{
			// Only these two deterministic entries. Use the engine's own keyword
			// and equipment filters, including enchantments without a power bonus.
			RE::TESForm* args[]{ hit.attacker, spell, hit.target };
			return entry && hit.attacker->HasPerk(perk) && entry->CheckConditionFilters(3, args) ? factor : 1.f;
		}
	};

	inline PowerEntry enchantPower, boundPower;
	inline RE::EffectSetting* carrier{};
	inline std::array<RE::SpellItem*, 4> boundSpells{};
	inline std::array<RE::SpellItem*, 5> blessings{};
	inline RE::SpellItem* shockChain{};
	inline std::array<RE::SpellItem*, 4> waves{};

	inline bool DamageEffect(const RE::EffectSetting* base)
	{
		if (!base || base == carrier)
			return false;
		using AV = RE::ActorValue;
		using Type = RE::EffectArchetype;
		const auto resource = [](AV av) { return av == AV::kHealth || av == AV::kMagicka || av == AV::kStamina; };
		if (!base->IsHostile())
			return false;
		switch (base->GetArchetype()) {
		case Type::kDualValueModifier:
			return resource(base->data.primaryAV) || resource(base->data.secondaryAV);
		case Type::kValueModifier:
		case Type::kPeakValueModifier:
		case Type::kAbsorb:
			return resource(base->data.primaryAV);
		default:
			return false;
		}
	}

	struct Enchant
	{
		static bool Run(RE::ActorMagicCaster* caster, RE::MagicItem* spell, RE::Actor* target, RE::TESForm* source, bool load)
		{
			Scope scope;
			const auto weapon = source ? source->As<RE::TESObjectWEAP>() : nullptr;
			const auto actor = caster ? caster->GetCasterAsActor() : nullptr;
			if (actor && actor->IsPlayerRef() && target && target != actor && weapon && weapon->IsMelee() &&
				spell && spell->GetSpellType() == RE::MagicSystem::SpellType::kEnchantment &&
				spell->GetCastingType() == RE::MagicSystem::CastingType::kFireAndForget) {
				const auto high = actor->currentProcess ? actor->currentProcess->high : nullptr;
				const auto attack = high ? high->attackData.get() : nullptr;
				if (const auto strike = StrikeTiming::Resolve(RE::PlayerCharacter::GetSingleton(), attack))
					scope.contact = { actor, target, spell, *strike, attack->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack) };
			}
			return next(caster, spell, target, source, load);
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	struct WeaponHit
	{
		static void Run(RE::Actor* target, RE::HitData& hit)
		{
			Scope scope;
			const auto actor = hit.aggressor.get();
			if (target && actor && actor->IsPlayerRef() && target != actor.get() && hit.weapon && hit.weapon->IsMelee() &&
				!hit.flags.any(RE::HitData::Flag::kBash, RE::HitData::Flag::kPredictDamage)) {
				if (const auto strike = StrikeTiming::Resolve(RE::PlayerCharacter::GetSingleton(), hit.attackData.get()))
					scope.contact = { actor.get(), target, nullptr, *strike, hit.flags.any(RE::HitData::Flag::kPowerAttack) };
			}
			next(target, hit);
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	struct Magnitude
	{
		static void Run(std::uint32_t id, RE::Actor* actor, RE::MagicItem* spell, RE::TESObjectREFR* target, float* value)
		{
			next(id, actor, spell, target, value);
			const auto hit = Scope::current;
			if (!hit || !actor || actor != hit->attacker || target != hit->target || !spell || !value ||
				id != static_cast<std::uint32_t>(RE::BGSEntryPoint::ENTRY_POINT::kModSpellMagnitude))
				return;
			// 33278+60 passes &ActiveEffect::magnitude. STB's adjustment hook
			// has run by now. Preserve its work and the outgoing perk/temper pass.
			static_assert(offsetof(RE::ActiveEffect, magnitude) == 0x78);
			const auto effect = reinterpret_cast<RE::ActiveEffect*>(reinterpret_cast<std::uintptr_t>(value) - 0x78);
			float applied = 1.f;
			bool bound = false;
			if (hit->enchantment) {
				// STB casts the chosen elemental SPEL from the carrier in 33763+4A3,
				// before the carrier's own outgoing magnitude pass. Only the nested
				// health effect delivers damage. Do not scale its parent or soul trap.
				bound = std::ranges::find(boundSpells, spell) != boundSpells.end() &&
					std::ranges::any_of(hit->enchantment->effects, [](const auto* e) { return e && e->baseEffect == carrier; });
				if ((!bound && hit->enchantment != spell) || !DamageEffect(effect->GetBaseObject()))
					return;
				if (bound)
					applied = boundPower.Applied(*hit, spell);
				else if (hit->power)
					applied = enchantPower.Applied(*hit, spell) * boundPower.Applied(*hit, spell);
			} else {
				if (std::ranges::find(blessings, spell) == blessings.end())
					return;
				// Blessings::Strike writes x1.5 to EFIT[0] only. Blood has a
				// second, mutually exclusive EFIT with its own constant base.
				if (hit->power && !spell->effects.empty() && effect->effect == spell->effects[0])
					applied = 1.5f;
			}
			const float before = *value;
			*value *= hit->strike.Scale(applied);
			if (EldenCombo::TraceEnabled())
				REX::INFO("EC {} {:08X} target={:08X} basePower={:.3f} scale={:.4f} {:.2f} -> {:.2f}",
					bound ? "bound" : "magic", spell->GetFormID(), hit->target->GetFormID(), applied, hit->strike.Scale(applied), before, *value);
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	// Inventory and PrismaWidgets both call BoundWeapons::Damage::Preview.
	// It evaluates the neutral fire spell with a null target. SE 23073 builds
	// this visitor on the stack, then 23074 applies one perk entry at a time.
	// Change only its output value, never the shared perk or spell forms.
	struct BoundPreview
	{
		struct Visitor
		{
			void* vtable;
			std::uint32_t id;
			RE::TESForm** args;
			float** outputs;
			RE::Actor* owner;
			std::uint8_t argCount;
			std::uint8_t outputCount;
		};
		static_assert(offsetof(Visitor, args) == 0x10 && offsetof(Visitor, outputs) == 0x18 &&
			offsetof(Visitor, owner) == 0x20 && offsetof(Visitor, argCount) == 0x28);

		static std::uint32_t Run(Visitor* visitor, RE::BGSEntryPointPerkEntry* entry)
		{
			if (entry != boundPower.entry || visitor->argCount != 3 || visitor->outputCount != 1 ||
				visitor->id != static_cast<std::uint32_t>(RE::BGSEntryPoint::ENTRY_POINT::kModSpellMagnitude) ||
				!visitor->args || visitor->args[1] != boundSpells.front() || visitor->args[2] ||
				!visitor->outputs || !visitor->outputs[0] || !visitor->owner || !visitor->owner->IsPlayerRef())
				return next(visitor, entry);

			auto& value = *visitor->outputs[0];
			const float before = value;
			const auto result = next(visitor, entry);
			if (before == value)
				return result;
			const auto& damage = EldenCombo::PowerDamageTargets();
			const auto actor = visitor->owner;
			const auto high = actor->currentProcess ? actor->currentProcess->high : nullptr;
			const auto attack = high ? high->attackData.get() : nullptr;
			const std::string_view event = attack && attack->event.c_str() ? attack->event.c_str() : "";
			const float target = EldenControls::CurrentJumpDamage().power ? damage.jump :
				event.find("Sprint") != std::string_view::npos ? damage.sprint :
				AttackDamage::Power(damage.ground, damage.fullCharge, EldenCombo::ChargeFraction(actor));
			value = AttackDamage::BoundPreview(before, value, boundPower.factor, target);
			if (EldenCombo::TraceEnabled()) {
				static thread_local float lastPower{};
				if (lastPower != target) {
					lastPower = target;
					REX::INFO("EC bound preview: power={:.3f} {:.2f} -> {:.2f}", target, before, value);
				}
			}
			return result;
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	// SpawnBlessShockChain creates the explosion inside Blessings::Strike.
	// SE 35450 copies these fields into each successive projectile's spell and power.
	// Scale the actual chain, leaving the shared SpellItem alone.
	struct Chain
	{
		static void Run(RE::ChainExplosion* explosion)
		{
			static_assert(offsetof(RE::ChainExplosion, unk180) == 0x180 && offsetof(RE::ChainExplosion, unk194) == 0x194);
			const auto hit = Scope::current;
			if (hit && hit->attacker && !hit->enchantment && explosion->unk180 == reinterpret_cast<std::uintptr_t>(shockChain)) {
				const auto power = std::bit_cast<float>(explosion->unk194);
				explosion->unk194 = std::bit_cast<std::uint32_t>(power * hit->strike.Scale(hit->power ? 1.5f : 1.f));
			}
			next(explosion);
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	struct Wave
	{
		RE::ProjectileHandle handle;
		RE::MagicItem* spell;
		float scale;
	};
	inline std::mutex waveMutex;
	inline std::unordered_map<std::uint32_t, Wave> launched;

	inline void ClearWaves()
	{
		std::scoped_lock lock(waveMutex);
		launched.clear();
	}

	struct WaveLaunch
	{
		static RE::ProjectileHandle* Run(RE::ProjectileHandle* handle, RE::Projectile::LaunchData& data)
		{
			auto* result = next(handle, data);
			if (!result || !data.shooter || !data.shooter->IsPlayerRef() || !data.spell ||
				std::ranges::find(waves, data.spell) == waves.end())
				return result;
			const auto player = RE::PlayerCharacter::GetSingleton();
			const auto high = player->currentProcess ? player->currentProcess->high : nullptr;
			const auto attack = high ? high->attackData.get() : nullptr;
			const auto projectile = result->get();
			if (!projectile || projectile->spell != data.spell)
				return result;
			if (const auto strike = StrikeTiming::Resolve(player, attack, true)) {
				// WeaponWaves::MakeShot applies the normal ENCH power perk only for non-dual heavies.
				const bool power = attack->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack);
				const float applied = power && EldenCombo::PairedType(player) < 0 ? enchantPower.factor : 1.f;
				std::scoped_lock lock(waveMutex);
				std::erase_if(launched, [](const auto& pair) { return !pair.second.handle.get(); });
				launched.insert_or_assign(result->native_handle(), Wave{ *result, data.spell, strike->WaveScale(applied) });
			}
			return result;
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	// SE 33683 runs once per effect and target. STB first installs the magnitude
	// from the actual enchantment. Keep the handle for the entire area of effect.
	struct WaveEffect
	{
		struct Callback
		{
			std::byte padding[0x28];
			RE::Projectile* projectile;
		};
		static void Run(Callback* callback, RE::ActiveEffect* effect)
		{
			next(callback, effect);
			if (!effect || !effect->spell || std::ranges::find(waves, effect->spell) == waves.end() ||
				!callback->projectile || !DamageEffect(effect->GetBaseObject()))
				return;
			const auto handle = callback->projectile->GetHandle().native_handle();
			std::scoped_lock lock(waveMutex);
			const auto found = launched.find(handle);
			if (found != launched.end() && found->second.spell == effect->spell)
				effect->magnitude *= found->second.scale;
		}
		static inline REL::Relocation<decltype(Run)> next;
	};

	inline bool Install(RE::TESDataHandler* forms)
	{
		// Chain existing STB calls. Refuse a partial installation if an opcode changed.
		const auto enchant = REL::ID(37799).address() + 0x138;
		const auto hit = REL::ID(37673).address() + 0x3C0;
		const auto magnitude = REL::ID(33278).address() + 0x60;
		const auto launch = REL::ID(33672).address() + 0x377;
		for (auto site : { enchant, hit, magnitude, launch })
			if (*reinterpret_cast<const std::uint8_t*>(site) != 0xE8)
				return false;

		enchantPower.Load(forms->LookupForm<RE::BGSPerk>(0x0CF788, "Skyrim.esm"));
		boundPower.Load(forms->LookupForm<RE::BGSPerk>(0x0E9B4F, "STB.esp"));
		carrier = forms->LookupForm<RE::EffectSetting>(0x1421FF, "STB.esp");
		constexpr RE::FormID boundIDs[]{ 0x014F85, 0x014F86, 0x014F88, 0x014F87 };
		for (std::size_t i = 0; i < boundSpells.size(); ++i)
			boundSpells[i] = forms->LookupForm<RE::SpellItem>(boundIDs[i], "STB.esp");
		constexpr RE::FormID ids[]{ 0x014959, 0x01495C, 0x01495F, 0x01496B, 0x1020A7 };
		for (std::size_t i = 0; i < blessings.size(); ++i)
			blessings[i] = forms->LookupForm<RE::SpellItem>(ids[i], "STB.esp");
		shockChain = forms->LookupForm<RE::SpellItem>(0x018C5D, "STB.esp");
		constexpr RE::FormID waveIDs[]{ 0x014960, 0x014962, 0x014961, 0x01496C };
		for (std::size_t i = 0; i < waves.size(); ++i)
			waves[i] = forms->LookupForm<RE::SpellItem>(waveIDs[i], "STB.esp");
		if (!enchantPower.entry || !boundPower.entry || !carrier || !shockChain ||
			std::ranges::find(boundSpells, nullptr) != boundSpells.end() ||
			std::ranges::find(blessings, nullptr) != blessings.end() || std::ranges::find(waves, nullptr) != waves.end())
			return false;

		auto& trampoline = REL::GetTrampoline();
		Enchant::next = trampoline.write_call<5>(enchant, Enchant::Run);
		WeaponHit::next = trampoline.write_call<5>(hit, WeaponHit::Run);
		Magnitude::next = trampoline.write_call<5>(magnitude, Magnitude::Run);
		WaveLaunch::next = trampoline.write_call<5>(launch, WaveLaunch::Run);
		WaveEffect::next = REL::Relocation<std::uintptr_t>(RE::VTABLE_MagicCaster__PostCreationCallback[0]).write_vfunc(1, WaveEffect::Run);
		Chain::next = REL::Relocation<std::uintptr_t>(RE::VTABLE_ChainExplosion[0]).write_vfunc(0xA2, Chain::Run);
		const auto visitor = RE::VTABLE___HandleEntryPointVisitor[0].address();
		if (*reinterpret_cast<const std::uintptr_t*>(visitor) == REL::ID(23074).address())
			BoundPreview::next = REL::Relocation<std::uintptr_t>(visitor).write_vfunc(0, BoundPreview::Run);
		else
			REX::WARN("EC bound preview disabled: unexpected entry point visitor");
		REX::INFO("EC magic enabled: ENCH x{:.3f}, bound x{:.3f}, blessings x1.5", enchantPower.factor, boundPower.factor);
		return true;
	}
}
