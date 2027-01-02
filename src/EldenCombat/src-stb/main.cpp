#include <array>
#include <atomic>
#include <cctype>
#include <numbers>
#include <set>

#include <Windows.h>
#undef ERROR

#include "AttackSpeed.h"
#include "EldenAttackMotion.h"
#include "EldenCombo.h"
#include "EldenCompatibilityV1.h"
#include "EldenControls.h"
#include "GitVersion.h"
#include "STBWeaponSets.h"
#include "WeaponMagic.h"

// CommonLib declares this destructor for engine objects. The port owns its attack-data copy.
RE::BGSAttackData::~BGSAttackData() = default;

namespace
{
	bool HasAuthoredMotion(RE::Actor* a_actor)
	{
		const bool authored = EldenControls::UseAttackMotion() && EldenAttackMotion::HasAuthoredMotion(a_actor);
		static thread_local bool previous = false;
		if (std::exchange(previous, authored) != authored && EldenCombo::TraceEnabled()) {
			REX::INFO("движение атаки EC: движение из клипа {}", authored ? "включено" : "отпущено");
		}
		return authored;
	}

	bool CanMoveOut(RE::Actor* a_actor)
	{
		const bool allowed = !EldenControls::UseAttackMotion() || EldenAttackMotion::CanMoveOut(a_actor);
		static thread_local bool previous = true;
		if (std::exchange(previous, allowed) != allowed && EldenCombo::TraceEnabled()) {
			REX::INFO("выход из атаки EC: окно движения {}", allowed ? "открыто" : "закрыто");
		}
		return allowed;
	}

	std::atomic_bool g_compatibilityReady{ false };
	const STB::EldenCompatibility::V1 g_compatibility{
	    sizeof(STB::EldenCompatibility::V1),
	    EldenControls::STBEldenCombatCanDodgeLanding,
	    EldenControls::STBEldenCombatPrepareLandingDodge,
	    HasAuthoredMotion,
	    CanMoveOut
	};

	bool IsSprintAttack(std::string_view a_event)
	{
		a_event = AttackSpeed::SourceEvent(a_event);
		return AttackSpeed::LightSprint(a_event) ||
		       a_event == "attackPowerStart_Sprint" || a_event == "attackPowerStart_SprintLeftHand" ||
		       a_event == "attackPowerStart_2HMSprint" || a_event == "attackPowerStart_2HWSprint";
	}

	bool IsGroundPower(std::string_view a_event)
	{
		return a_event == "attackPowerStartInPlace" || a_event == "attackPowerStartInPlaceLeftHand" ||
		       a_event == "attackPowerStartForward" || a_event == "attackPowerStartForwardLeftHand" ||
		       a_event == "attackPowerStartBackward" || a_event == "attackPowerStartBackLeftHand" ||
		       a_event == "attackPowerStartLeft" || a_event == "attackPowerStartLeftLeftHand" ||
		       a_event == "attackPowerStartRight" || a_event == "attackPowerStartRightLeftHand";
	}

	bool HasTwoMeleeWeapons(RE::Actor* a_actor)
	{
		const auto oneHanded = [](const RE::TESForm* a_form) {
			const int type = EldenCombo::WeaponType(a_form);
			return type >= 1 && type <= 4;
		};
		return oneHanded(a_actor->GetEquippedObject(false)) && oneHanded(a_actor->GetEquippedObject(true));
	}

	struct ReduceDamage
	{
		static float STBPerkMultiplier(RE::Actor* a_actor)
		{
			if (!normalizationPerk || !a_actor->HasPerk(normalizationPerk)) {
				return 1.0f;
			}
			for (const auto entry : normalizationPerk->perkEntries) {
				const auto point = skyrim_cast<RE::BGSEntryPointPerkEntry*>(entry);
				if (!point || !point->IsEntryPoint(RE::BGSEntryPoint::ENTRY_POINT::kModPowerAttackDamage) ||
				    point->entryData.function != RE::BGSEntryPointPerkEntry::Function::kMultiplyValue ||
				    (!point->conditions.empty() && !point->conditions[0].IsTrue(a_actor, nullptr))) {
					continue;
				}
				const auto data = skyrim_cast<RE::BGSEntryPointFunctionDataOneValue*>(point->functionData);
				if (data && data->data > 0.0f) {
					return data->data;
				}
			}
			return 1.0f;
		}

		static float DamageMultiplier(const RE::HitData& a_hit, RE::Actor* a_attacker, std::string_view a_event)
		{
			const float record = a_hit.attackData->data.damageMult;
			const bool sprint = IsSprintAttack(a_event);
			if (record <= 0.0f || (!sprint && !IsGroundPower(a_event)) || EldenControls::JumpAttacking() ||
			    !a_hit.weapon || !a_hit.weapon->IsMelee() || a_hit.weapon->IsHandToHandMelee() ||
			    HasTwoMeleeWeapons(a_attacker)) {
				const float charge = EldenCombo::ChargeDamageMult(a_attacker);
				REX::INFO("урон силовой STB: {}, ATKD ×{:.3f}, заряд ×{:.3f}, урон {:.2f} -> {:.2f}",
				    a_event, record, charge, a_hit.totalDamage, a_hit.totalDamage * charge);
				return charge;
			}

			// STB задаёт ×2,3 только спринтовым событиям без суффикса порта.
			const float attackMult = sprint && !a_event.ends_with("_TSWElden") ? 2.3f : record;
			const float base = attackMult * STBPerkMultiplier(a_attacker);
			const float fraction = sprint ? 0.0f : EldenCombo::ChargeFraction(a_attacker);
			const auto& damage = EldenCombo::PowerDamageTargets();
			const float target = sprint ? damage.sprint : std::lerp(damage.ground, damage.fullCharge, fraction);
			const float multiplier = target / base;
			REX::INFO("урон силовой STB: {}, ATKD ×{:.3f}, база STB ×{:.3f}, заряд {:.0f}%, цель ×{:.3f}, урон {:.2f} -> {:.2f}",
			    a_event, record, base, fraction * 100.0f, target, a_hit.totalDamage, a_hit.totalDamage * multiplier);
			return multiplier;
		}

		static void Run(RE::HitData* a_hit, bool a_arg)
		{
			if (a_hit && a_hit->attackData && !a_hit->flags.any(RE::HitData::Flag::kBash)) {
				const auto attacker = a_hit->aggressor.get();
				if (attacker && attacker->IsPlayerRef()) {
					const float incoming = a_hit->totalDamage;
					const auto player = RE::PlayerCharacter::GetSingleton();
					const auto strike = a_hit->weapon && a_hit->weapon->IsMelee() && !a_hit->weapon->IsHandToHandMelee() &&
						(!a_hit->flags.any(RE::HitData::Flag::kPredictDamage) || EldenControls::CurrentJumpDamage().power) ?
						StrikeTiming::Resolve(player, a_hit->attackData.get()) : std::nullopt;
					if (strike) {
						float applied = 1.f;
						// STB DualPowerDamage already cancels both ATKD and the race perk
						// for a power attack with two weapons, including a one-hand heavy.
						if ((strike->jumpPower || a_hit->flags.any(RE::HitData::Flag::kPowerAttack)) && !HasTwoMeleeWeapons(player)) {
							const auto text = a_hit->attackData->event.c_str();
							const std::string_view event = text ? text : "";
							const float record = IsSprintAttack(event) && !event.ends_with("_TSWElden") ?
								2.3f : a_hit->attackData->data.damageMult;
							applied = record * STBPerkMultiplier(player);
						}
						a_hit->totalDamage *= strike->Scale(applied);
						if (strike->jumpPower && EldenCombo::TraceEnabled() && !a_hit->flags.any(RE::HitData::Flag::kPredictDamage))
							REX::INFO("EC jump heavy: weapon={:08X} target={:08X} base={:.3f} power={:.3f} hits={} perHit={:.4f} {:.2f} -> {:.2f}",
								a_hit->weapon->GetFormID(), a_hit->target.native_handle(), applied, strike->power,
								strike->cycle.hits, strike->Scale(), incoming, a_hit->totalDamage);
					} else {
						if (a_hit->flags.any(RE::HitData::Flag::kPowerAttack)) {
							const auto event = a_hit->attackData->event.c_str();
							a_hit->totalDamage *= event ? DamageMultiplier(*a_hit, attacker.get(), event) :
								EldenCombo::ChargeDamageMult(attacker.get());
						}
						if (!a_hit->weapon || a_hit->weapon->IsMelee())
							a_hit->totalDamage *= EldenCombo::CurrentDamageStep(player, a_hit->attackData.get()).scale;
					}
					if (EldenCombo::TraceEnabled() && (strike || a_hit->flags.any(RE::HitData::Flag::kMeleeAttack)) &&
					    !a_hit->flags.any(RE::HitData::Flag::kPredictDamage)) {
						const auto event = a_hit->attackData->event.c_str();
						const auto target = a_hit->target.get();
						REX::INFO("попадание EC: {} рука, оружие {:08X}, цель {:08X}, ATKD {}, урон {:.2f} -> {:.2f}",
						    a_hit->flags.any(RE::HitData::Flag::kLeftHand) ? "левая" : "правая",
						    a_hit->weapon ? a_hit->weapon->GetFormID() : RE::FormID{ 0 },
						    target ? target->GetFormID() : RE::FormID{ 0 }, event ? event : "-", incoming, a_hit->totalDamage);
					}
				}
			}
			next(a_hit, a_arg);
		}

		static inline RE::BGSPerk* normalizationPerk;
		static inline REL::Relocation<decltype(Run)> next;
	};

	struct SprintInputTrace
	{
		enum : std::uint32_t { kForward = 1, kLeft = 2, kRight = 4, kSprint = 8 };

		struct State
		{
			bool requested;
			bool sprinting;
			int sync;

			bool operator==(const State&) const = default;
		};

		struct Input
		{
			std::uint32_t keys;
			RE::NiPoint2 move;
			RE::NiPoint2 previous;
			float threshold;
			State state;
		};

		struct MotionWindow
		{
			std::uint32_t keys{ 0 };
			RE::NiPoint3 position{};
			std::uint64_t lastAt{ 0 };
			std::uint64_t settledAt{ 0 };
			std::uint64_t elapsed{ 0 };
			std::uint64_t sprinting{ 0 };
			std::uint64_t graph{ 0 };
			std::uint64_t sync{ 0 };
			float distance{ 0.0f };
			RE::NiPoint2 displacement{};
		};

		static State ReadState(RE::PlayerCharacter* a_player)
		{
			int sync = -1;
			a_player->GetGraphVariableInt("iSyncSprintState", sync);
			return { a_player->playerFlags.isSprinting, a_player->IsSprinting(), sync };
		}

		static void Install(std::uintptr_t a_decision)
		{
			enabled = ::GetPrivateProfileIntW(L"Diagnostics", L"SprintInput", 0,
			    LR"(.\Data\SKSE\Plugins\STB_EldenCombat.ini)") != 0;
			if (!enabled) {
				return;
			}
			if (const auto ini = RE::INISettingCollection::GetSingleton()) {
				threshold = ini->GetSetting("fSprintStopThreshold:Controls");
			}
			const auto engine = REL::ID(39673).address();
			const auto* sync = reinterpret_cast<const std::uint8_t*>(engine + 0x15A);
			REX::INFO("диагностика спринта: решение {}, адрес 0x{:X}, переход синхронизации {:02X} {:02X}, порог {:.3f}",
			    a_decision == engine ? "Skyrim 39673" : "перехват", a_decision, sync[0], sync[1],
			    threshold ? threshold->GetFloat() : -1.0f);
		}

		static std::optional<Input> Read(RE::PlayerCharacter* a_player)
		{
			if (!enabled || !a_player || a_player->IsOnMount()) {
				return std::nullopt;
			}
			const auto controls = RE::PlayerControls::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			const auto events = RE::UserEvents::GetSingleton();
			const auto devices = RE::BSInputDeviceManager::GetSingleton();
			const auto keyboard = devices ? devices->GetKeyboard() : nullptr;
			if (!controls || !map || !events || !keyboard || !map->IsMovementControlsEnabled()) {
				return std::nullopt;
			}
			const auto down = [&](const RE::BSFixedString& event) {
				const auto key = map->GetMappedKey(event.c_str(), RE::INPUT_DEVICE::kKeyboard);
				return key < 0xFF && (keyboard->curState[key] & 0x80) != 0;
			};
			const std::uint32_t keys = (down(events->forward) ? kForward : 0u) | (down(events->strafeLeft) ? kLeft : 0u) |
			    (down(events->strafeRight) ? kRight : 0u) | (down(events->sprint) ? kSprint : 0u);
			const auto state = ReadState(a_player);
			const bool tracking = (keys & kSprint) != 0 || state.requested || state.sprinting || state.sync > 0;
			const bool forward = (keys & kForward) != 0;
			const bool active = tracking || forward;
			if (!std::exchange(wasTracking, active) && !active) {
				return std::nullopt;
			}
			return Input{ keys, controls->data.moveInputVec, controls->data.prevMoveVec,
			    threshold ? threshold->GetFloat() : -1.0f, state };
		}

		static std::string MovementClips(RE::PlayerCharacter* a_player)
		{
			RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
			if (!a_player->GetAnimationGraphManager(manager) || !manager) {
				return "?";
			}
			const RE::BSSpinLockGuard guard(manager->updateLock);
			if (manager->activeGraph >= manager->graphs.size()) {
				return "?";
			}
			const auto& graph = manager->graphs[manager->activeGraph];
			const auto root = graph ? graph->behaviorGraph : nullptr;
			if (!root || !root->activeNodes) {
				return "?";
			}
			const auto setup = graph->characterInstance.setup.get();
			const auto strings = setup && setup->data ? setup->data->stringData.get() : nullptr;
			std::set<std::string_view> paths;
			for (const auto& info : *root->activeNodes) {
				const auto node = info.nodeClone;
				if (!node || *reinterpret_cast<const std::uintptr_t*>(node) != RE::VTABLE_hkbClipGenerator[0].address()) {
					continue;
				}
				const auto clip = static_cast<const RE::hkbClipGenerator*>(node);
				const auto name = clip->animationName.c_str();
				if (!name) {
					continue;
				}
				const std::string_view path(name);
				const auto base = path.substr(path.find_last_of("/\\") + 1);
				const auto has = [&](std::string_view word) {
					return std::ranges::search(base, word, [](char a, char b) {
						return std::tolower(static_cast<unsigned char>(a)) == b;
					}).begin() != base.end();
				};
				if (!has("walk") && !has("run") && !has("sprint")) {
					continue;
				}
				const auto file = strings && clip->animationBindingIndex < strings->animationNames.size() ?
				    strings->animationNames[clip->animationBindingIndex].c_str() : nullptr;
				paths.emplace(file && *file ? file : name);
			}
			std::string result;
			for (auto path : paths) {
				if (!result.empty()) {
					result += " | ";
				}
				result += path;
			}
			return result.empty() ? "?" : result;
		}

		static void ReportMotion(RE::PlayerCharacter* a_player, const Input& a_input, const State& a_after,
		    bool a_portAttack, std::uint64_t a_now)
		{
			if (motionRows[a_input.keys] >= 16 || !(a_input.keys & kForward) || a_portAttack || a_player->IsAttacking() ||
			    a_player->IsInMidair()) {
				motion = {};
				return;
			}
			const auto position = a_player->GetPosition();
			const auto delta = a_now - motion.lastAt;
			const auto dx = position.x - motion.position.x;
			const auto dy = position.y - motion.position.y;
			const float step = std::hypot(dx, dy);
			if (motion.keys != a_input.keys || delta > 250 || step > 160.0f) {
				motion = { a_input.keys, position, a_now, a_now + 150 };
				return;
			}
			if (delta == 0) {
				return;
			}
			const auto previousAt = motion.lastAt;
			motion.position = position;
			motion.lastAt = a_now;
			if (previousAt < motion.settledAt) {
				return;
			}
			bool graphSprinting = false;
			a_player->GetGraphVariableBool("IsSprinting", graphSprinting);
			motion.elapsed += delta;
			motion.distance += step;
			motion.displacement.x += dx;
			motion.displacement.y += dy;
			motion.sprinting += a_after.sprinting ? delta : 0;
			motion.graph += graphSprinting ? delta : 0;
			motion.sync += a_after.sync > 0 ? delta : 0;
			if (motion.elapsed < 350) {
				return;
			}
			const auto ms = static_cast<float>(motion.elapsed);
			REX::INFO("замер спринта: W{} A{} D{} клавиша {} | {:.1f} ед/с за {:.2f} с | "
			          "флаг {:.0f}%, граф {:.0f}%, синхр. {:.0f}% | предыдущий ввод ({:.2f}, {:.2f})",
			    (a_input.keys & kForward) != 0, (a_input.keys & kLeft) != 0,
			    (a_input.keys & kRight) != 0, (a_input.keys & kSprint) != 0,
			    motion.distance * 1000.0f / ms, ms / 1000.0f,
			    100.0f * motion.sprinting / ms, 100.0f * motion.graph / ms, 100.0f * motion.sync / ms,
			    a_input.previous.x, a_input.previous.y);
			constexpr auto degrees = 180.0f / std::numbers::pi_v<float>;
			const auto body = a_player->GetAngleZ() * degrees;
			const bool moving = std::hypot(motion.displacement.x, motion.displacement.y) > 1.0f;
			const auto direction = std::atan2(motion.displacement.x, motion.displacement.y) * degrees;
			const auto relative = moving ? std::format("{:.0f}°", std::remainder(direction - body, 360.0f)) : "—";
			const auto camera = RE::PlayerCamera::GetSingleton();
			REX::INFO("движение STB: {} лицо, шаг {}, бег {}, спринт {}, корпус {:.0f}°, ход относительно корпуса {}, клипы: {}",
			    camera && camera->IsInFirstPerson() ? 1 : 3, static_cast<bool>(a_player->actorState1.walking),
			    static_cast<bool>(a_player->actorState1.running), a_after.sprinting, body, relative, MovementClips(a_player));
			++motionRows[a_input.keys];
			motion = { a_input.keys, position, a_now, a_now };
		}

		static void Report(RE::PlayerCharacter* a_player, const Input& a_input, bool a_portAttack, bool a_deferred)
		{
			const auto after = ReadState(a_player);
			const bool passes = a_input.threshold >= 0.0f && a_input.previous.y > 0.0f &&
			                    std::abs(a_input.previous.x) < a_input.threshold;
			const bool blocking = a_player->IsBlocking();
			const bool wantBlock = a_player->actorState2.wantBlocking;
			const auto change = std::tuple{ a_input.keys, a_input.state, after, passes, a_portAttack, a_deferred, blocking, wantBlock };
			const auto now = ::GetTickCount64();
			ReportMotion(a_player, a_input, after, a_portAttack, now);
			// Keep input edges and changes in sprint state for the whole session.
			// Only the periodic sample of unchanged movement needs a quota.
			if ((change == last && (rows >= 240 || now - lastAt < 500u)) ||
			    (now - lastAt < 50 && a_input.keys == std::get<0>(last) &&
			        a_deferred == std::get<5>(last) && blocking == std::get<6>(last) && wantBlock == std::get<7>(last))) {
				return;
			}
			last = change;
			lastAt = now;
			++rows;
			bool graph = false;
			a_player->GetGraphVariableBool("IsSprinting", graph);
			REX::INFO("диагностика спринта: W{} A{} D{} спринт{} | ввод ({:.2f}, {:.2f}), предыдущий ({:.2f}, {:.2f}), порог {:.2f}, "
			          "ввод разрешён {} | запрос {}->{}, sync {}->{}, флаг {}->{} | {} | блок {}/{}, бег {}, граф {}, запас {:.1f}",
			    (a_input.keys & kForward) != 0, (a_input.keys & kLeft) != 0,
			    (a_input.keys & kRight) != 0, (a_input.keys & kSprint) != 0,
			    a_input.move.x, a_input.move.y, a_input.previous.x, a_input.previous.y, a_input.threshold, passes,
			    a_input.state.requested, after.requested, a_input.state.sync, after.sync,
			    a_input.state.sprinting, after.sprinting, a_portAttack ? "атака со спринта" : a_deferred ? "ждём выход из блока" : "обычное решение",
			    wantBlock, blocking, a_player->IsRunning(), graph,
			    a_player->GetActorValue(RE::ActorValue::kStamina));
		}

		static inline bool enabled = false;
		static inline bool wasTracking = false;
		static inline const RE::Setting* threshold = nullptr;
		static inline std::uint32_t rows = 0;
		static inline std::array<std::uint8_t, 16> motionRows{};
		static inline MotionWindow motion{};
		static inline std::uint64_t lastAt = 0;
		static inline std::tuple<std::uint32_t, State, State, bool, bool, bool, bool, bool> last{};
	};

	struct SprintAttackMotion
	{
		static RE::HighProcessData* High(RE::Actor* a_actor)
		{
			return a_actor && a_actor->currentProcess ? a_actor->currentProcess->high : nullptr;
		}

		static bool IsPortSprintAttack(RE::PlayerCharacter* a_player, const RE::BGSAttackData& a_attack)
		{
			const auto camera = RE::PlayerCamera::GetSingleton();
			const auto state = a_player->GetAttackState();
			using State = RE::ATTACK_STATE_ENUM;
			if (!camera || camera->IsInFirstPerson() || state == State::kNone || state >= State::kBash ||
			    a_player->actorState2.wantBlocking || !a_attack.event.c_str()) {
				return false;
			}
			const std::string_view event = a_attack.event.c_str();
			const bool left = event == "attackStartSprintLeftHand" || event == "attackPowerStart_SprintLeftHand";
			if (event.ends_with("_TSWElden") || !IsSprintAttack(event)) {
				return false;
			}
			const int type = EldenCombo::WeaponType(a_player->GetEquippedObject(left));
			return type > 0 && EldenCombo::HasMoveset(type);
		}

		static bool Exiting(RE::PlayerCharacter* a_player)
		{
			const auto camera = RE::PlayerCamera::GetSingleton();
			return ownsMotion && camera && !camera->IsInFirstPerson() && !a_player->actorState2.wantBlocking &&
			       !a_player->IsInMidair() && !EldenControls::IsDodging(a_player) && EldenCombo::SprintAttackClipActive(a_player);
		}

		static void StopRunning(RE::PlayerCharacter* a_player)
		{
			a_player->actorState1.sprinting = 0;
			if (auto* movement = a_player->movementController.get()) {
				// В CommonLib STB это MovementControllerNPC::SetSprinting, слот 0x0A.
				using SetSprinting = void(RE::MovementControllerNPC*, bool);
				const auto vtable = *reinterpret_cast<const std::uintptr_t* const*>(movement);
				const REL::Relocation<SetSprinting> setSprinting{ vtable[0x0A] };
				setSprinting(movement, false);
			}
			a_player->SetGraphVariableBool("IsSprinting", false);
			a_player->SetGraphVariableInt("iSyncSprintState", 0);
		}

		static bool Update(RE::PlayerCharacter* a_player)
		{
			auto* high = High(a_player);
			const auto current = high ? high->attackData.get() : nullptr;
			const bool useMotion = EldenControls::UseAttackMotion();
			const bool canOwn = useMotion && !a_player->actorState2.wantBlocking &&
			                    !a_player->IsInMidair() && !EldenControls::IsDodging(a_player);
			const auto state = a_player->GetAttackState();
			using State = RE::ATTACK_STATE_ENUM;
			if (canOwn && current && current != localAttack.get() && IsPortSprintAttack(a_player, *current)) {
				// Штатное событие уже запустило спринтовый клип. Только запись текущего
				// удара игрока получает имя, отличное от шести событий ветки спринта STB.
				// Данные расы, стоимость, множители и флаги остаются исходными.
				const auto source = high->attackData;
				RE::NiPointer<RE::BGSAttackData> copy{ new RE::BGSAttackData() };
				copy->data = source->data;
				const std::string event = std::string{ source->event.c_str() } + "_TSWElden";
				copy->event = RE::BSFixedString{ event.c_str() };
				originalAttack = source;
				localAttack = copy;
				high->attackData = copy;
				ownsMotion = true;
				REX::INFO("спринт TSWElden: {} — атака без удержания спринта", source->event.c_str());
			}
			const bool attacking = canOwn && high && localAttack && high->attackData.get() == localAttack.get() &&
			                       state != State::kNone && state < State::kBash;
			if (attacking || (canOwn && Exiting(a_player))) {
				StopRunning(a_player);
				if (attacking) {
					a_player->SetGraphVariableBool("bAllowRotation", true);
				}
				return true;
			}
			if (ownsMotion) {
				const bool wasLocal = high && localAttack && current == localAttack.get();
				if (wasLocal) {
					high->attackData = originalAttack;
				}
				localAttack.reset();
				originalAttack.reset();
				ownsMotion = false;
				if (state == State::kNone || (!useMotion && wasLocal)) {
					a_player->SetGraphVariableBool("bAllowRotation", false);
				}
				REX::INFO("спринт TSWElden: клип атаки завершён");
			}
			return false;
		}

		static bool Run(RE::Actor* a_actor, float a_delta, RE::NiPoint3* a_translation, RE::NiPoint3* a_rotation, bool* a_flag)
		{
			if (a_actor && a_actor->IsPlayerRef() && !a_actor->actorState2.wantBlocking) {
				const auto player = static_cast<RE::PlayerCharacter*>(a_actor);
				const auto high = High(player);
				const auto attack = high ? high->attackData.get() : nullptr;
				if ((attack && (IsPortSprintAttack(player, *attack) ||
				                (localAttack && attack == localAttack.get() && player->IsAttacking() && EldenControls::UseAttackMotion()))) ||
				    Exiting(player)) {
					return engine(a_actor, a_delta, a_translation, a_rotation, a_flag);
				}
			}
			return next(a_actor, a_delta, a_translation, a_rotation, a_flag);
		}

		static void Decide(RE::PlayerCharacter* a_player)
		{
			const auto input = SprintInputTrace::Read(a_player);
			const bool landing = a_player && EldenControls::JumpLanding();
			if (landing) {
				StopRunning(a_player);
			}
			const bool portAttack = landing || (a_player && Update(a_player));
			const bool deferred = !portAttack && EldenControls::DeferBlockSprint(a_player);
			if (!portAttack && !deferred) {
				decision(a_player);
			}
			if (input) {
				SprintInputTrace::Report(a_player, *input, portAttack, deferred);
			}
		}

		static void Tick(RE::PlayerCharacter* a_player, float a_delta)
		{
			Update(a_player);
			update(a_player, a_delta);
			Update(a_player);
		}

		static void Install()
		{
			const auto motionSite = REL::ID(41160).address() + 0x111;
			const auto decisionSite = REL::ID(39375).address() + 0xDAE;
			if (*reinterpret_cast<const std::uint8_t*>(motionSite) != 0xE8 ||
			    *reinterpret_cast<const std::uint8_t*>(decisionSite) != 0xE8) {
				REX::ERROR("спринт TSWElden: неизвестные точки движения или решения спринта");
				return;
			}
			engine = REL::ID(31949);
			next = REL::GetTrampoline().write_call<5>(motionSite, Run);
			decision = REL::GetTrampoline().write_call<5>(decisionSite, Decide);
			SprintInputTrace::Install(decision.address());
			update = REL::Relocation<std::uintptr_t>(RE::VTABLE_PlayerCharacter[0]).write_vfunc(0xAD, Tick);
			REX::INFO("спринт TSWElden: движение, поворот и завершение спринта подключены");
		}

		static inline REL::Relocation<decltype(Run)> next;
		static inline REL::Relocation<decltype(Run)> engine;
		static inline REL::Relocation<decltype(Decide)> decision;
		static inline REL::Relocation<decltype(Tick)> update;
		static inline RE::NiPointer<RE::BGSAttackData> localAttack;
		static inline RE::NiPointer<RE::BGSAttackData> originalAttack;
		static inline bool ownsMotion = false;
	};

	struct LandingMovement
	{
		static float Clamp(RE::NiPoint3* a_speeds, void* a_limits)
		{
			const float speed = next(a_speeds, a_limits);
			if (!EldenControls::JumpLanding()) {
				return speed;
			}
			if (a_speeds) {
				*a_speeds = {};
			}
			return 0.0f;
		}

		static void Install()
		{
			// Штатный лимит скорости WASD в MovementHandlerAgentPlayerControls::UpdateSmallDelta.
			const auto site = REL::ID(40937).address() + 0x2BE;
			if (*reinterpret_cast<const std::uint8_t*>(site) != 0xE8) {
				REX::ERROR("приземление STB: вызов ограничения скорости игрока не найден");
				return;
			}
			next = REL::GetTrampoline().write_call<5>(site, Clamp);
		}

		static inline REL::Relocation<decltype(Clamp)> next;
	};

	const RE::BGSKeyword* g_actorTypeNPC{};

	template <bool Left>
	struct AttackSpeedChannel
	{
		static float Run(RE::ActorValueOwner* a_owner, RE::TESObjectWEAP* a_weapon, bool a_left)
		{
			const float speed = next(a_owner, a_weapon, a_left);
			const auto player = RE::PlayerCharacter::GetSingleton();
			const auto camera = RE::PlayerCamera::GetSingleton();
			if (!player || a_owner != static_cast<RE::ActorValueOwner*>(player) || !camera || camera->IsInFirstPerson() ||
			    !a_weapon || !a_weapon->IsMelee() || a_weapon->IsHandToHandMelee()) {
				return speed;
			}
			const int type = EldenCombo::WeaponType(a_weapon);
			if (!EldenCombo::HasMoveset(type)) {
				return speed;
			}
			// Та же шкала, под которую генерировались файлы gen_ec_anims.py.
			constexpr float reference[]{ 1.f, 1.f, 1.3f, 0.9f, 0.8f, 0.75f, 0.7f, 1.f, 1.f, 1.f, 0.6f };
			const float record = a_weapon->GetSpeed();
			if (!std::isfinite(record) || record <= 0.01f || type < 0 || type >= std::size(reference)) {
				return speed;
			}
			const auto process = player->currentProcess;
			const auto attack = process && process->high ? process->high->attackData.get() : nullptr;
			const auto event = attack && attack->event.c_str() ? std::string_view{ attack->event.c_str() } : std::string_view{};
			const bool twoHanded = !Left && (type == 5 || type == 6 || type == 10);
			const bool sprint = twoHanded && player->IsAttacking() && IsSprintAttack(event);
			const bool dual = event.find("DualWield") != std::string_view::npos;
			const auto source = AttackSpeed::SourceEvent(event);
			const bool lightSprint = AttackSpeed::LightSprint(source);
			const int pairType = dual || lightSprint ? EldenCombo::PairedType(player) : -1;
			AttackSpeed::Pair pair{};
			using Flag = RE::AttackData::AttackFlag;
			using Kind = EldenCombo::Kind;
			const std::string* moveset = nullptr;
			if ((pairType >= 0 || type == 2) && g_actorTypeNPC && attack && !attack->data.flags.any(Flag::kBashAttack)) {
				const auto race = player->GetRace();
				const bool humanoid = race && race->HasKeyword(g_actorTypeNPC);
				const bool power = attack->data.flags.any(Flag::kPowerAttack);
				const bool jump = EldenControls::JumpAttacking();
				if (pairType >= 0) {
					pair = { event, humanoid, player->IsSneaking(), power, jump };
					if (pair.Light())
						moveset = EldenCombo::AttackMoveset(Kind::kPaired);
				} else if (humanoid && !jump && source.ends_with("LeftHand") == Left) {
					// У пары ПКМ бьёт правой. Танто и кинжал имеют один тип оружия,
					// но темп выбираем по набору анимаций именно этой атаки.
					const bool ground = power ?
						IsGroundPower(source) || source == "attackPowerStart_Sprint" || source == "attackPowerStart_SprintLeftHand" :
						source == "attackStart" || source == "attackStartLeftHand" || lightSprint;
					if (ground)
						moveset = EldenCombo::AttackMoveset(Left ? Kind::kLeft : power ? Kind::kHeavy : Kind::kLight);
				}
			}
			// Замер STB при скорости 1: канал двуручного / скорость записи = 1,17.
			// Клипы TSWElden рассчитаны на ×1,5 от записи в обычном ударе и ×1 со спринта.
			constexpr float stbTwoHandedBase = 1.17f;
			const float groundReference = moveset ? AttackSpeed::GroundReference(*moveset, reference[type]) : reference[type];
			const float clipReference = twoHanded ? (sprint ? 1.0f : reference[type] * 1.5f) / stbTwoHandedBase : groundReference;
			const float base = speed * clipReference / record;
			AttackSpeed::Rates rates{ base, base };
			std::string_view mode;
			if (pair.Light()) {
				const auto windows = moveset ? AttackDamage::Find(*moveset) : nullptr;
				auto timing = windows ? windows->timing : AttackSpeed::PairTiming{};
				float average = record;
				float leftReference = groundReference;
				// STB усредняет обе руки. Смешанные HKX записаны под тип левой
				// руки в серии и под единичный множитель в спринте.
				const auto other = player->GetEquippedObject(!Left);
				const auto weapon = other ? other->As<RE::TESObjectWEAP>() : nullptr;
				const int otherType = EldenCombo::WeaponType(weapon);
				if (weapon && otherType >= 1 && otherType <= 4) {
					const float otherSpeed = weapon->GetSpeed();
					if (std::isfinite(otherSpeed) && otherSpeed > 0.01f)
						average = (record + otherSpeed) * 0.5f;
					if (type != otherType) {
						leftReference = reference[Left ? type : otherType];
						timing.sprint = 1.f / leftReference;
					}
				}
				rates = AttackSpeed::LightPairRates(speed, average, leftReference, timing, lightSprint, pair.RemoveBonus());
				mode = lightSprint ? " (парный спринт)" : " (парная серия)";
			} else if (Left && pairType >= 0 && dual) {
				// Силовые и прыжки сохраняют прежнюю обработку левого канала.
				rates.playback = std::min(base * 0.72f, reference[type] * 0.82f);
				mode = " (парная атака, ×0.72 с потолком)";
			} else if (twoHanded) {
				mode = sprint ? " (двуручный, спринт)" : " (двуручный, темп TSW)";
			}
			if (moveset && *moveset == "erdlc_backhandblade" && type == 2) {
				mode = pair.Light() ? (lightSprint ? " (парный спринт танто)" : " (парная серия танто)") : " (танто)";
			} else if (moveset && rates.ApplyGroundSpeed(*moveset)) {
				mode = pair.Light() ? (lightSprint ? " (парный спринт кинжалов ×0.80)" : " (парная серия кинжалов ×0.80)") :
				                     " (кинжал ×0.80)";
			}
			if (!Left && type >= 1 && type <= 4)
				StrikeTiming::soloRate.store(rates.baseline);
			static thread_local RE::FormID lastWeapon = 0;
			static thread_local std::string_view lastMode;
			if (lastWeapon != a_weapon->GetFormID() || lastMode != mode) {
				REX::INFO("темп STB: {:08X}, {} рука, скорость записи {:.3f}, канал {:.3f} -> {:.3f}{}{}, база {:.3f}",
				    a_weapon->GetFormID(), Left ? "левая" : "правая", record, speed, rates.playback, mode,
				    pair.RemoveBonus() ? " без ×1.30 STB" : "", rates.baseline);
				lastWeapon = a_weapon->GetFormID();
				lastMode = mode;
			}
			return rates.playback;
		}

		static void Install(std::uint64_t a_function)
		{
			const auto site = REL::ID(a_function).address() + 0x29;
			if (*reinterpret_cast<const std::uint8_t*>(site) != 0xE8) {
				REX::ERROR("темп STB: канал {} руки не найден", Left ? "левой" : "правой");
				return;
			}
			next = REL::GetTrampoline().write_call<5>(site, Run);
		}

		static inline REL::Relocation<decltype(Run)> next;
	};

	bool SupportsCombatMovement()
	{
		const auto tdm = GetModuleHandleW(L"TrueDirectionalMovement.dll");
		if (!tdm)
			return false;
		if (GetProcAddress(tdm, "STB_GetAttackRotationMultipliers"))
			return true;
		if (!GetProcAddress(tdm, "RequestPluginAPI"))
			return false;

		// В MCM режимы с оружием в руках и в ножнах независимы. Как и в TDM, настройки игрока важнее базовых.
		for (const auto path : { LR"(.\Data\MCM\Settings\TrueDirectionalMovement.ini)", LR"(.\Data\MCM\Config\TrueDirectionalMovement\settings.ini)" }) {
			wchar_t mode[16]{};
			::GetPrivateProfileStringW(L"DirectionalMovement", L"uDirectionalMovementDrawn", L"-", mode, 16, path);
			if (std::wstring_view{ mode } != L"-")
				return std::wstring_view{ mode } == L"1";
		}
		return false;
	}

	void Install(SKSE::MessagingInterface::Message* a_message)
	{
		if (a_message->type == SKSE::MessagingInterface::kPostPostLoad) {
			EldenCombo::PreparePoseSync();
			return;
		}
		if (a_message->type == SKSE::MessagingInterface::kPreLoadGame || a_message->type == SKSE::MessagingInterface::kNewGame) {
			if (g_compatibilityReady.load(std::memory_order_acquire)) {
				EldenControls::ClearTransient();
				EldenCombo::ClearTransient();
				StrikeTiming::soloRate.store(0.f);
				WeaponMagic::ClearWaves();
			}
			return;
		}
		if (a_message->type != SKSE::MessagingInterface::kDataLoaded) {
			return;
		}
		if (!SupportsCombatMovement()) {
			REX::ERROR("STB Elden Combat: требуется TDM Modified или режим Vanilla Style с оружием в руках. После смены режима перезапустите игру");
			return;
		}
		const auto forms = RE::TESDataHandler::GetSingleton();
		if (!forms || !forms->LookupForm<RE::TESGlobal>(0x91B, "STB_EldenCombat.esp")) {
			REX::ERROR("STB Elden Combat: отсутствует ESP со счетчиками атак");
			return;
		}
		// Maxsu может перехватить нижний обработчик и принудительно передать силовую.
		if (GetModuleHandleW(L"MaxsuPowerAttackControl.dll")) {
			REX::ERROR("STB Elden Combat: обнаружен Better PowerAttack Control. Отключите его перед запуском порта");
			return;
		}
		const auto site = REL::ID(42832).address() + 0x37C;
		if (*reinterpret_cast<const std::uint8_t*>(site) != 0xE8) {
			REX::ERROR("STB Elden Combat: не найден вызов ReduceDamage");
			return;
		}
		ReduceDamage::normalizationPerk = forms->LookupForm<RE::BGSPerk>(0x00FAFD, "STB.esp");
		if (!WeaponMagic::Install(forms))
			REX::ERROR("EC magic disabled: check STB.esp forms, power perks and SE 1.5.97 hooks");
		ReduceDamage::next = REL::GetTrampoline().write_call<5>(site, ReduceDamage::Run);
		STBWeaponSets::Install(forms);
		EldenCombo::Install();
		EldenControls::Install();
		EldenCombo::InstallDamageMenu();
		LandingMovement::Install();
		SprintAttackMotion::Install();
		if (GetModuleHandleW(L"STB.dll"))
			g_actorTypeNPC = forms->LookupForm<RE::BGSKeyword>(0x013794, "Skyrim.esm");
		AttackSpeedChannel<false>::Install(41694);
		AttackSpeedChannel<true>::Install(41695);
		g_compatibilityReady.store(true, std::memory_order_release);
		REX::INFO("STB Elden Combat: комбо, ввод и заряд подключены, движение атак от первого лица ведёт STB");
	}
}

void EldenControls::StopBlockSprint(RE::PlayerCharacter* player)
{
	bool graph = false;
	int sync = 0;
	player->GetGraphVariableBool("IsSprinting", graph);
	player->GetGraphVariableInt("iSyncSprintState", sync);
	if (player->IsSprinting() || graph || sync > 0) {
		SprintAttackMotion::StopRunning(player);
		player->NotifyAnimationGraph("SprintStop");
		if (EldenCombo::TraceEnabled())
			REX::INFO("блок EC: выход из спринта перед блоком, граф {}, sync {}", graph, sync);
	}
}

extern "C" __declspec(dllexport) const STB::EldenCompatibility::V1* STBEldenCombat_GetCompatibilityV1()
{
	return g_compatibilityReady.load(std::memory_order_acquire) ? &g_compatibility : nullptr;
}

SKSE_PLUGIN_QUERY(const SKSE::QueryInterface* a_skse, SKSE::PluginInfo* a_info)
{
	a_info->infoVersion = SKSE::PluginInfo::kVersion;
	a_info->name = "STB_EldenCombat";
	a_info->version = 1;
	return !a_skse->IsEditor() && a_skse->RuntimeVersion() == SKSE::RUNTIME_SSE_1_5_97;
}

SKSE_PLUGIN_LOAD(const SKSE::LoadInterface* a_skse)
{
	SKSE::Init(a_skse, { .logName = "STB_EldenCombat", .logPattern = "[%H:%M:%S.%e] [%l] %v", .trampoline = true, .trampolineSize = 256 });
	REX::INFO("STB_EldenCombat ({})", GitVersion::HASH);
	return SKSE::GetMessagingInterface()->RegisterListener(Install);
}
