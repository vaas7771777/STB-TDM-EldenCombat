#include "EldenControls.h"
#ifdef TSW_STB_PORT
#	include "BackhandScabbard.h"
#	include "LandingRoll.h"
#endif

#include "DualSpin.h"
#include "EldenCombo.h"
#include "Modules.h"

#include <Windows.h>
#include <charconv>
#undef ERROR
#undef GetObject
#ifdef TSW_STB_PORT
#	include "Spellsword.h"
#endif

// Разбор движка — шапка src/DualSpin.cpp: AttackBlockHandler +0x28 тип атаки (2 — правая), +0x30 / +0x38 указатели на Setting
// задержки первой и следующих силовых (HandleRightAttackEvent 41364 ставит fInitial/fSubsequentPowerAttackDelay 509496/509497,
// HandlePowerAttacks 41363 сравнивает с ними удержание). Подменяем указатели на копию Setting со значением «никогда».
// Переходы графа (1hm_behavior, 1HM_AttackBehavior): легкая -> легкая по attackStart в окне [weaponSwing .. AttackWinEnd(Left)],
// легкая -> силовая без окна, из силовых (AttackPower*) в атаки переходов нет.
namespace EldenControls
{
	namespace
	{
#ifdef TSW_STB_PORT
		constexpr auto  kSettingsPath = "Data/SKSE/Plugins/STB_EldenCombat.ini";
#else
		constexpr auto  kSettingsPath = "Data/SKSE/Plugins/TSW_Elden.ini";
#endif
		constexpr int   kRight = 2;
		constexpr int   kLeftType = 1;  // AttackBlockHandler +0x28: удар левой
		constexpr float kNever = 100000.0f;
		constexpr float kStep = 0.02f;  // с между попытками подать удар из буфера

		struct Settings
		{
			bool  rmbPower{ false };  // ПКМ (мышь) — силовая правой на нажатии
			bool  lmbNoHold{ false };  // ЛКМ — без силовой по удержанию
			bool  buffer{ false };     // нажатие во время удара ждет окна комбо
			float bufferTime{ 1.0f };  // с: сколько ждать окна (и сколько пробовать, если граф не принял)
			int   blockKey{ 0 };       // блок на клавише клавиатуры, 0 — не трогать
			bool  blockFilter{ false };  // blockStart без клавиши блока игроку не отдаем (ставится вместе с хуком графа)
			bool  jumpAttack{ false };   // удар в прыжке (патч поведения tswjump)
			bool  pairAttacks{ false };  // пара одноручного: ПКМ — удар левой EC (у двух мечей — парный), без силовых по удержанию
			bool  log{ true };
		} g_settings;

		using Kind = EldenCombo::Kind;
		constexpr const char* kKindName[]{ "легкая", "силовая", "левой", "парная" };

		const char* KindName(Kind a_kind)
		{
			return kKindName[static_cast<int>(a_kind)];
		}

		// Удар в прыжке (патч tswjump, tools/gen_tsw_jump.py): в корне 0_master состояния TSW_JumpAttackLight/Heavy с клипом EC на
		// все тело. Атаку ставим сами, как движок для обычной: данные атаки расы (attackStart / attackPowerStartForward — цена, урон
		// силовой), состояние kDraw, событие графу. Дальше ведут аннотации клипа (weaponSwing, HitFrame, капсула Precision,
		// attackStop) и TSW_JumpAttackEnd — граф возвращается в позу падения. Пока удар идет, JumpFall* движка в граф не пускаем
		// (иначе вершина прыжка оборвала бы удар); приземление посреди удара — обычное, состояние атаки снимаем
		struct Jump
		{
			bool  active{ false };
			bool  power{ false };
			float since{ 0.0f };
			int   droppedFall{ 0 };
#ifdef TSW_STB_PORT
			bool used{ false };
			bool grounded{ false };
			bool landing{ false };
			bool seenClip{ false };
			bool guardWarned{ false };
			float phaseSince{ 0.0f };
			RE::NiPoint2 airVelocity{};
			float landingBlendTime{ 0.0f };
			RE::NiPointer<RE::BGSAttackData> attackData;
			float endSince{ -1.0f };
#endif
		} g_jump;
#ifndef TSW_STB_PORT
		constexpr float kJumpMaxTime = 2.0f;  // с: удар в прыжке не может идти дольше (страховка)
#endif

		bool StartJumpAttack(RE::PlayerCharacter* a_player, bool a_power, bool a_pair);
		bool JumpAllowed(RE::PlayerCharacter* a_player);
		void EndJumpAttack(RE::PlayerCharacter* a_player, const char* a_why, bool a_reset, bool a_releaseMovement = false);

		alignas(RE::Setting) std::byte g_neverStorage[sizeof(RE::Setting)]{};
		RE::Setting* g_never{ nullptr };

		// удар, который ждет окна комбо или который граф еще не принял
		struct Pending
		{
			bool  active{ false };
			Kind  kind{ Kind::kLight };
			bool  released{ false };   // ЛКМ уже отпущена: после удара подать и отпускание (замах -> удар)
			bool  cancelled{ false };  // силовую уже оборвали
			float since{ 0.0f };
			float nextTry{ 0.0f };
			int   attempts{ 0 };
			int   waitState{ -1 };     // состояние атаки, в котором ждали окна (для лога)
			bool  fadeLogged{ false }; // уже писали «ждет, пока погаснет клип»
			float fadeFrom{ 0.0f };    // с какого момента ждем, пока погаснет клип прошлого удара (0 — не ждали)
#ifdef TSW_STB_PORT
			float readySince{ -1.0f };
			const RE::TESForm* right = nullptr;
			const RE::TESForm* left = nullptr;
#endif
		} g_pending;
		constexpr float kFadeWaitMax = 0.4f;  // с: дольше клип прошлого удара не ждем

		bool g_swallowLmbUp{ false };  // отпускание ЛКМ буферного нажатия — не движку
		bool g_blockKeyHeld{ false };  // клавиша блока (BlockKey) на клавиатуре зажата
		bool g_rdfMoment{ false };     // подаем удар вместо атаки RDF после уворота (RdfAttack): уворот еще идет, буфер его не ждет
		bool g_rmbMouse{ false };      // движок сейчас разбирает ПКМ мыши (ProcessButton) — удар левой от нее, а не блок с клавиши
		bool g_rmbHeld{ false };       // ПКМ мыши силовой зажата (заряд силовой, EldenCombo)
		int  g_rmbButton{ 1 };         // номер этой кнопки мыши в DirectInput (1 — правая)

		// RDF читает ввод сам (InputCollector, UpdateHook StartBlock — см. DualSpin.cpp) и на нажатие ПКМ шлет графу blockStart в обход
		// AttackBlockHandler; патч tswbc («блок отменяет атаку») обрывал им силовую (заход 2026-11-20 22:40: «нажатие блока»,
		// blockStartOut посреди силовой). В раскладке Elden блок — только клавиша блока: blockStart без нее игроку не отдаем.
		bool EldenGrip(RE::PlayerCharacter* a_player);
		bool EldenPair(RE::PlayerCharacter* a_player);

#ifdef TSW_STB_PORT
		bool OwnsBlockKey(RE::PlayerCharacter* a_player);
		bool Grounded(RE::PlayerCharacter* a_player);
		bool Dodging(RE::PlayerCharacter* a_player);
		void InterruptForDefense(RE::PlayerCharacter* a_player, const char* a_reason, bool a_dodge = false);
		bool QueueLandingDodge(RE::PlayerCharacter* a_player, const RE::BSFixedString& a_event);
		std::uint64_t g_dodgeRequestUntil{ 0 };
		bool g_wasDodging{ false };
		bool g_dodgeOpening{ false };
		// Activation can run on a worker and for any actor. Only the player thread
		// may inspect the player's graph and change input, combo or sprint state.
		std::atomic<bool> g_checkDodgeClip{ false };
		bool g_stbMouseDetached{ false };
		bool SpellGrip(RE::PlayerCharacter* a_player);
		bool g_spellActive{ false };
		Spellsword::Options g_spellOptions;
		Spellsword::Press g_spellPress;
		std::uint16_t g_originalKeyboardKey{ 0xFF };
		std::uint32_t g_spellAttackButton{ 0 };
		bool g_refreshBindings{ true };
		std::atomic<bool> g_stbPowerPressed{ false };
		std::uint16_t g_originalMouseKey{ 1 };
		std::atomic<JumpDamage> g_jumpDamage{};
		std::atomic<bool> g_jumpLanding{ false };
		std::atomic<std::uint64_t> g_jumpExitUntil{ 0 };
		struct QueuedLandingDodge
		{
			bool active = false;
			bool attempted = false;
			RE::BSFixedString event;
			float deadline = 0.0f;
			float nextTry = 0.0f;
		} g_landingDodge;
		LandingRoll g_landingRoll;
		constexpr std::int32_t kDefaultRootState = 14;  // Default_State in the STB 0_Master graph.

		void ClearLandingDodge(bool a_cancel = false)
		{
			if (a_cancel && g_landingDodge.active) {
				g_dodgeRequestUntil = 0;
			}
			g_landingDodge = {};
		}
		// A jump requested during landing and an attack requested for that jump are distinct from ground combo input.
		struct QueuedJump
		{
			bool active = false;
			RE::INPUT_DEVICE device = RE::INPUT_DEVICE::kKeyboard;
			std::uint32_t key = 0;
			float deadline = 0.0f;
			float nextTry = 0.0f;
			bool afterRoll = false;
			bool submitted = false;
		} g_queuedJump;
		struct QueuedAirAttack
		{
			bool active = false;
			bool power = false;
			bool pair = false;
			bool sawAir = false;
			float deadline = 0.0f;
			float nextTry = 0.0f;
			const RE::TESForm* right = nullptr;
			const RE::TESForm* left = nullptr;
		} g_queuedAirAttack;
		float g_jumpIntentUntil = 0.0f;

		void ClearQueuedJumpInput()
		{
			g_queuedJump = {};
			g_queuedAirAttack = {};
			g_jumpIntentUntil = 0.0f;
		}
		struct LandingVelocity
		{
			float x = 0.0f;
			float y = 0.0f;
		};
		std::atomic<LandingVelocity> g_landingVelocity{};
		std::atomic<bool> g_landingMotion{ false };
		std::atomic<float> g_landingWeight{ 0.0f };
		float g_landingReleaseTime = 0.0f;
		float g_landingReleaseWeight = 0.0f;
		const RE::BSFixedString kJumpGraphGuard{ "STB_EldenJumpActive" };
		const RE::BSFixedString kPlayerEntry{ "STB_EldenPlayerEntry" };
		constexpr float kSourceFrame = 1.0f / 30.0f;
		constexpr float kLandingRelease = 0.10f;
		constexpr float kRecoveryMoveAdvance = 4.0f * kSourceFrame;
		constexpr float kRecoveryAttackAdvance = 3.0f * kSourceFrame;

		float SmoothStep(float a_value)
		{
			const float t = std::clamp(a_value, 0.0f, 1.0f);
			return t * t * t * (10.0f + t * (6.0f * t - 15.0f));
		}

		void ResetLandingMotion()
		{
			g_landingMotion.store(false);
			g_landingWeight.store(0.0f);
			g_landingVelocity.store({});
			g_landingReleaseTime = 0.0f;
			g_landingReleaseWeight = 0.0f;
		}
		struct LandingRequest
		{
			RE::hkbCharacter* character = nullptr;
			float phase = 0.0f;
		};
		std::mutex g_landingLock;
		LandingRequest g_landingRequest;

		void ClearLandingRequest()
		{
			std::lock_guard lock(g_landingLock);
			g_landingRequest = {};
		}

		struct JumpTiming
		{
			float hitEnd = 0.0f;
			float phaseOffset = 0.0f;
			float move = 0.0f;
			float light = 0.0f;
			float heavy = 0.0f;
			float left = 0.0f;
			float jump = 0.0f;
			float firstSwing = 0.0f;
			std::uint8_t hits{};
			std::uint8_t swings{};
		};

		JumpTiming ReadJumpTiming(const RE::hkaAnimation& a_animation, std::string_view a_name)
		{
			const float end = a_animation.duration;
			JumpTiming timing{ end, 0.0f, end, end, end, end, end, end };
			float lastContact = 0.0f;
			for (const auto& track : a_animation.annotationTracks) {
				for (const auto& marker : track.annotations) {
					const std::string_view tag = marker.text.c_str() ? marker.text.c_str() : "";
					if (tag == "STB_JumpCancelMove") {
						timing.move = marker.time;
					} else if (tag == "STB_JumpCancelLight") {
						timing.light = marker.time;
					} else if (tag == "STB_JumpCancelHeavy") {
						timing.heavy = marker.time;
					} else if (tag == "STB_JumpCancelLeft") {
						timing.left = marker.time;
					} else if (tag == "STB_JumpCancelJump") {
						timing.jump = marker.time;
					} else if (tag.starts_with("STB_JumpPhaseOffset:")) {
						const auto value = tag.substr(sizeof("STB_JumpPhaseOffset:") - 1);
						std::from_chars(value.data(), value.data() + value.size(), timing.phaseOffset);
					} else if (tag.starts_with("STB_JumpAirHitEnd:")) {
						const auto value = tag.substr(sizeof("STB_JumpAirHitEnd:") - 1);
						std::from_chars(value.data(), value.data() + value.size(), timing.hitEnd);
					} else if (tag == "weaponSwing" || tag == "weaponLeftSwing") {
						++timing.swings;
						timing.firstSwing = std::min(timing.firstSwing, marker.time);
					} else if (tag == "Collision_AttackEnd" || tag == "HitFrame" || tag == "HitFrame.Left" ||
					           tag.starts_with("Collision_Remove.Node(")) {
						if (tag == "HitFrame" || tag == "HitFrame.Left")
							++timing.hits;
						lastContact = std::max(lastContact, marker.time);
					}
				}
			}
			if (a_name.starts_with("STB_JumpAttackLand")) {
				const bool shortLanding = a_name.ends_with("Short_Clip");
				const float settle = (a_name.find("Heavy") != std::string_view::npos ? 8.0f : 7.0f) * kSourceFrame;
				const float safe = shortLanding ? settle : lastContact + kSourceFrame;
				const auto earlier = [end, safe](float window, float advance) {
					// An absent or end-of-clip cancel marker must keep its authored meaning.
					if (window >= end - 0.0025f) {
						return window;
					}
					return std::min(window, std::max(safe, window - advance));
				};
				timing.move = earlier(timing.move, kRecoveryMoveAdvance);
				timing.jump = earlier(timing.jump, kRecoveryMoveAdvance);
				timing.light = earlier(timing.light, kRecoveryAttackAdvance);
				timing.heavy = earlier(timing.heavy, kRecoveryAttackAdvance);
				timing.left = earlier(timing.left, kRecoveryAttackAdvance);
			}
			return timing;
		}

		std::optional<RE::NiPoint2> ReadJumpMotion(const RE::hkaAnimation& a_animation, float a_time)
		{
			std::optional<RE::NiPoint2> last;
			float lastTime = 0.0f;
			for (const auto& track : a_animation.annotationTracks) {
				for (const auto& marker : track.annotations) {
					const std::string_view tag = marker.text.c_str() ? marker.text.c_str() : "";
					if (!tag.starts_with("STB_JumpMotion:")) {
						continue;
					}
					const auto value = tag.substr(sizeof("STB_JumpMotion:") - 1);
					RE::NiPoint2 point{};
					const auto x = std::from_chars(value.data(), value.data() + value.size(), point.x);
					if (x.ec != std::errc{} || x.ptr == value.data() + value.size() || *x.ptr != ' ' ||
					    std::from_chars(x.ptr + 1, value.data() + value.size(), point.y).ec != std::errc{}) {
						continue;
					}
					if (marker.time >= a_time) {
						if (!last || marker.time <= lastTime) {
							return point;
						}
						const float weight = std::clamp((a_time - lastTime) / (marker.time - lastTime), 0.0f, 1.0f);
						return RE::NiPoint2{ std::lerp(last->x, point.x, weight), std::lerp(last->y, point.y, weight) };
					}
					last = point;
					lastTime = marker.time;
				}
			}
			return last;
		}

		// Тот же SetLinearVelocityImpl, что использует оригинальный Elden Combat.
		// Подменяется только горизонтальная скорость игрока в наземной фазе прыжковой атаки.
		template <int Controller>
		struct LandingVelocityHook
		{
			static void thunk(RE::bhkCharacterController* a_controller, const RE::hkVector4& a_velocity)
			{
				if (g_landingMotion.load() && a_controller && a_controller->context.currentState == RE::hkpCharacterStateType::kOnGround) {
					const auto player = RE::PlayerCharacter::GetSingleton();
					if (player && player->GetCharController() == a_controller && UseAttackMotion()) {
						const float weight = g_landingWeight.load();
						if (weight <= 0.0f || (!JumpAttacking() && player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone)) {
							return func(a_controller, a_velocity);
						}
						const auto velocity = g_landingVelocity.load();
						const float scale = RE::bhkWorld::GetWorldScale();
						return func(a_controller, RE::hkVector4(
						    std::lerp(a_velocity.quad.m128_f32[0], velocity.x * scale, weight),
						    std::lerp(a_velocity.quad.m128_f32[1], velocity.y * scale, weight), a_velocity.quad.m128_f32[2], 0.0f));
					}
				}
				func(a_controller, a_velocity);
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

		// STB blends the old attack out for about 0.2 s. IsDodging can still be
		// zero during A and the first part of B. C is Post, open to the next action.
		bool DodgeEntryClip(std::string_view name)
		{
			return name.ends_with("Sidestep_Clip_A") || name.ends_with("Sidestep_Clip_B") ||
			       name.ends_with("Roll_Clip_A") || name.ends_with("Roll_Clip_B");
		}

		// OAR выбирает замену в Activate. После цепочки уже доступен реальный HKX оружия игрока.
		struct LandingActivate
		{
			static void thunk(RE::hkbClipGenerator* a_clip, const RE::hkbContext& a_context)
			{
				const std::string_view name = a_clip->name.c_str() ? a_clip->name.c_str() : "";
				const bool landing = name.starts_with("STB_JumpAttackLand");
				const bool dodge = DodgeEntryClip(name);
				if (landing) {
					a_clip->startTime = 0.0f;
				}
				func(a_clip, a_context);
				if (dodge)
					g_checkDodgeClip.store(true, std::memory_order_release);
				if (!landing) {
					return;
				}
				std::lock_guard lock(g_landingLock);
				if (!g_landingRequest.character || g_landingRequest.character != a_context.character) {
					return;
				}
				const float phase = g_landingRequest.phase;
				g_landingRequest = {};
				const auto control = a_clip->animationControl.get();
				const auto anim = control && control->binding ? control->binding->animation.get() : nullptr;
				if (!anim) {
					REX::WARN("приземление STB: не удалось выбрать кадр клипа {}", a_clip->name.c_str());
					return;
				}
				const auto timing = ReadJumpTiming(*anim, a_clip->name.c_str());
				// Полное приземление продолжает общую шкалу попаданий. Short начинается с подготовки
				// к контакту, как в Bevy: пропуск этой фазы переносил персонажа сразу в глубокий присед.
				const bool shortLanding = std::string_view(a_clip->name.c_str()).ends_with("Short_Clip");
				const float start = shortLanding ? 0.0f : std::clamp(std::nextafter(phase, std::numeric_limits<float>::infinity()),
				    0.0f, std::max(0.0f, anim->duration - 0.002f));
				// hkbClipGenerator::setLocalTime (SE 1.5.97) синхронизирует время клипа и animationControl.
				static const REL::Relocation<void (*)(RE::hkbClipGenerator*, float)> setLocalTime{ REL::ID(58609) };
				a_clip->startTime = start;
				setLocalTime(a_clip, 0.0f);
				REX::INFO("приземление Bevy: {} фаза {:.2f} -> кадр {:.2f}/{:.0f}, cancelMove через {:.2f} с",
				    a_clip->name.c_str(), phase / kSourceFrame, start / kSourceFrame, anim->duration / kSourceFrame, std::max(0.0f, timing.move - start));
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};
#endif

		struct GraphNotify
		{
			static bool thunk(RE::IAnimationGraphManagerHolder* a_holder, const RE::BSFixedString& a_event)
			{
				static const RE::BSFixedString blockStart{ "blockStart" };
				static const RE::BSFixedString jumpFall{ "JumpFall" };
				static const RE::BSFixedString jumpFallDirectional{ "JumpFallDirectional" };
#ifndef TSW_STB_PORT
				static const RE::BSFixedString jumpLand{ "JumpLand" };
				static const RE::BSFixedString jumpLandDirectional{ "JumpLandDirectional" };
#endif
				const auto                     player = RE::PlayerCharacter::GetSingleton();
				const bool                     own = player && a_holder && static_cast<RE::Actor*>(a_holder) == player;
#ifdef TSW_STB_PORT
				if (own && a_event.c_str()) {
					const std::string_view event{ a_event.c_str() };
					static const RE::BSFixedString rollStart{ "RollStart" };
					static const RE::BSFixedString rollStop{ "RollStop" };
					const bool dodge = a_event == rollStart || event.starts_with("RDF_DodgeStart");
					if (g_landingRoll.active && a_event == rollStop) {
						const bool accepted = func(a_holder, a_event);
						g_landingRoll.stopped |= accepted;
						return accepted;
					}
					if (dodge && (g_jump.active || (!g_wasDodging && !g_landingDodge.active &&
					    ::GetTickCount64() < g_jumpExitUntil.load()))) {
						return QueueLandingDodge(player, a_event);
					}
					if (dodge && !g_wasDodging &&
					    (EldenGrip(player) || SpellGrip(player) || EldenPair(player) || EldenCombo::Fists(player))) {
						// STB has already sent attackStop and owns RollStart retries.
						// A refused attempt must not consume the next click in EC.
						if (a_event == rollStart) {
							const bool accepted = func(a_holder, a_event);
							if (EldenCombo::TraceEnabled())
								REX::INFO("уворот EC: RollStart принят {}", accepted);
							if (!accepted)
								return false;
						}
						g_dodgeRequestUntil = ::GetTickCount64() + 120;
						g_wasDodging = true;
						InterruptForDefense(player, "уворот", true);
						if (a_event == rollStart)
							return true;
					}
					if (g_jump.active && event.starts_with("JumpLand") && event != "JumpLandEnd") {
						if (!g_jump.grounded && g_settings.log) {
							REX::INFO("удар в прыжке STB: получено {} — ждём устойчивого контакта с землёй", event);
						}
						return false;
					}
				}
#endif
				if (own && g_settings.blockFilter && a_event == blockStart && !g_blockKeyHeld && EldenGrip(player)) {
					if (g_settings.log) {
						REX::INFO("блок без клавиши блока убран (blockStart не от {:#x}, состояние атаки {})", g_settings.blockKey,
							static_cast<int>(player->GetAttackState()));
					}
					return false;
				}
				if (own && g_jump.active && (a_event == jumpFall || a_event == jumpFallDirectional)) {
					if (g_settings.log && g_jump.droppedFall++ == 0) {
						REX::INFO("удар в прыжке: {} движка не пущен — удар доигрывается", a_event.c_str());
					}
					return false;
				}
#ifdef TSW_STB_PORT
				return func(a_holder, a_event);
#else
				const bool result = func(a_holder, a_event);
				if (own && g_jump.active && (a_event == jumpLand || a_event == jumpLandDirectional)) {
					EndJumpAttack(player, "приземление посреди удара", true);
				}
				return result;
#endif
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

		float Now()
		{
#ifdef TSW_STB_PORT
			return InputClock();
#else
			return static_cast<float>(::GetTickCount64()) / 1000.0f;
#endif
		}

		float ReadFloat(const char* a_key, float a_default)
		{
			char buffer[64]{};
			if (::GetPrivateProfileStringA("EldenControls", a_key, "", buffer, sizeof(buffer), kSettingsPath) == 0) {
				return a_default;
			}
			std::string text{ buffer };
			std::ranges::replace(text, ',', '.');
			try {
				return std::stof(text);
			} catch (...) {
				return a_default;
			}
		}

		template <class T>
		T& Field(RE::AttackBlockHandler* a_handler, std::uintptr_t a_offset)
		{
			return *reinterpret_cast<T*>(reinterpret_cast<std::uintptr_t>(a_handler) + a_offset);
		}

		// правая — оружие ближнего боя; левая свободна (щит, факел, пусто) или в руках двуручное. С оружием или заклинанием в
		// левой ПКМ остается левой рукой, как у движка
		bool EldenGrip(RE::PlayerCharacter* a_player)
		{
			if (!a_player || a_player->GetWeaponState() != RE::WEAPON_STATE::kDrawn) {
				return false;
			}
			const auto right = a_player->GetEquippedObject(false);
			const auto weapon = right ? right->As<RE::TESObjectWEAP>() : nullptr;
			if (!weapon || !weapon->IsMelee() || weapon->IsHandToHandMelee()) {
				return false;
			}
			if (weapon->IsTwoHandedSword() || weapon->IsTwoHandedAxe()) {
				return true;
			}
			const auto left = a_player->GetEquippedObject(true);
			return !left || !(left->Is(RE::FormType::Weapon) || left->Is(RE::FormType::Spell));
		}

		bool OneHandMelee(const RE::TESForm* a_form)
		{
			const auto weapon = a_form ? a_form->As<RE::TESObjectWEAP>() : nullptr;
			return weapon && weapon->IsMelee() && !weapon->IsHandToHandMelee() && !weapon->IsTwoHandedSword() && !weapon->IsTwoHandedAxe();
		}

#ifdef TSW_STB_PORT
		bool SpellGrip(RE::PlayerCharacter* a_player)
		{
			if (!a_player || a_player->GetWeaponState() != RE::WEAPON_STATE::kDrawn)
				return false;
			const auto left = a_player->GetEquippedObject(true);
			if (!left || !left->Is(RE::FormType::Spell) || !OneHandMelee(a_player->GetEquippedObject(false)))
				return false;
			const auto camera = RE::PlayerCamera::GetSingleton();
			const auto input = RE::BSInputDeviceManager::GetSingleton();
			return camera && !camera->IsInFirstPerson() && input && !input->IsGamepadEnabled();
		}
#endif

		// пара одноручного ([EldenControls] PairAttacks): ЛКМ — парная серия, ПКМ — силовая правой, клавиша блока — блок парным
		bool EldenPair(RE::PlayerCharacter* a_player)
		{
			return g_settings.pairAttacks && a_player && a_player->GetWeaponState() == RE::WEAPON_STATE::kDrawn &&
			       OneHandMelee(a_player->GetEquippedObject(false)) && OneHandMelee(a_player->GetEquippedObject(true));
		}

		// два оружия одного типа, у которого есть парные удары (TSW_EC_Movesets.ini [Paired]): ПКМ — парная серия
		bool PairedSame(RE::PlayerCharacter* a_player)
		{
			return EldenPair(a_player) && EldenCombo::PairedType(a_player) >= 0;
		}

		// кулаки ([EldenControls] PairAttacks): как пара — ЛКМ удары EC правым, ПКМ — удар левым кулаком движка, в нем OAR играет
		// парную серию обоими кулаками (класс fist, PairedLight из ER; для DLL это серия Left)
		bool EldenFists(RE::PlayerCharacter* a_player)
		{
			return g_settings.pairAttacks && EldenCombo::Fists(a_player);
		}

		// ПКМ — удар левой EC: пара одноручного или кулаки
		bool LeftStrikes(RE::PlayerCharacter* a_player)
		{
			return EldenPair(a_player) || EldenFists(a_player);
		}

		// раскладка Elden у этого снаряжения: ЛКМ через буфер, без силовой по удержанию
		bool EldenInput(RE::PlayerCharacter* a_player)
		{
#ifdef TSW_STB_PORT
			if (SpellGrip(a_player))
				return true;
#endif
			return EldenGrip(a_player) || LeftStrikes(a_player);
		}

		bool InJumpState(RE::PlayerCharacter* a_player)
		{
			static const RE::BSFixedString inJump{ "bInJumpState" };
			bool                           value = false;
			return a_player->GetGraphVariableBool(inJump, value) && value;
		}

#ifdef TSW_STB_PORT
		bool JumpAirborne(RE::PlayerCharacter* a_player)
		{
			if (const auto controller = a_player->GetCharController()) {
				const auto state = controller->context.currentState;
				return state == RE::hkpCharacterStateType::kJumping || state == RE::hkpCharacterStateType::kInAir;
			}
			return a_player->IsInMidair();
		}

		bool Grounded(RE::PlayerCharacter* a_player)
		{
			const auto controller = a_player->GetCharController();
			return controller ? controller->context.currentState == RE::hkpCharacterStateType::kOnGround : !a_player->IsInMidair();
		}

		bool JumpInputEnabled(RE::PlayerCharacter* a_player)
		{
			const auto ui = RE::UI::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			const auto camera = RE::PlayerCamera::GetSingleton();
			return a_player && g_settings.jumpAttack && ui && !ui->GameIsPaused() && map &&
			       map->IsFightingControlsEnabled() && camera && !camera->IsInFirstPerson() && EldenInput(a_player) &&
			       !a_player->IsDead() && !a_player->IsStaggered() && !a_player->IsOnMount() &&
			       !g_blockKeyHeld && !a_player->IsBlocking() &&
			       (!Dodging(a_player) || (g_landingRoll.active && Grounded(a_player)));
		}
#endif

		// в воздухе, от 3-го лица (патч только у графа 3-го лица), с оружием, у которого есть класс EC (клипы удара в прыжке; у пары
		// одноручного ПКМ — PairedJump меча), без другой атаки
		bool JumpAllowed(RE::PlayerCharacter* a_player)
		{
#ifdef TSW_STB_PORT
			if (!g_settings.jumpAttack || g_jump.used || g_jump.active || !JumpAirborne(a_player) ||
			    (!InJumpState(a_player) && Now() >= g_jumpIntentUntil)) {
				return false;
			}
#else
			if (!g_settings.jumpAttack || g_jump.active || !a_player->IsInMidair() || !InJumpState(a_player)) {
				return false;
			}
#endif
			if (const auto camera = RE::PlayerCamera::GetSingleton(); camera && camera->IsInFirstPerson()) {
				return false;
			}
			const auto right = a_player->GetEquippedObject(false);
			const auto weapon = right ? right->As<RE::TESObjectWEAP>() : nullptr;
			constexpr int kFist = 0;
			const bool moveset = (weapon && (weapon->IsTwoHandedSword() || EldenCombo::HasMoveset(EldenCombo::WeaponType(weapon)))) ||
			                     (EldenFists(a_player) && EldenCombo::HasMoveset(kFist));
			return moveset && a_player->GetWeaponState() == RE::WEAPON_STATE::kDrawn &&
			       a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone;
		}

		// a_power — силовой (событие TSW_JumpAttackHeavy), иначе легкий (TSW_JumpAttackLight); a_pair — удар обеими руками, данные
		// двойной атаки. Пара одноручного: ЛКМ — легкий обеими (PairedJump в JumpAttackLight), ПКМ — силовой правой (JumpHeavy класса);
		// кулаки: ПКМ — силовой обеими (PairedJump кулаков в JumpAttackHeavy)
		bool StartJumpAttack(RE::PlayerCharacter* a_player, bool a_power, bool a_pair)
		{
			const auto  race = a_player->GetRace();
			const auto  map = race ? race->attackDataMap.get() : nullptr;
			const auto  process = a_player->currentProcess;
			const char* key = a_pair ? "attackStartDualWield" : a_power ? "attackPowerStartForward" : "attackStart";
			if (!map || !process || !process->high) {
				return false;
			}
			auto it = map->attackDataMap.find(RE::BSFixedString(key));
			if (it == map->attackDataMap.end() && a_pair) {
				key = "attackStart";
				it = map->attackDataMap.find(RE::BSFixedString(key));
			}
			if (it == map->attackDataMap.end()) {
				REX::ERROR("удар в прыжке: у расы {} нет данных атаки {}", race->GetFormEditorID(), key);
				return false;
			}
#ifdef TSW_STB_PORT
			// JumpFall/JumpLand могут прийти в самом Havok, минуя NotifyAnimationGraph.
			// Условие wildcard в 0_Master должно действовать ещё до события входа в атаку.
			if (!a_player->SetGraphVariableBool(kJumpGraphGuard, true)) {
				REX::ERROR("удар в прыжке STB: в графе нет переменной STB_EldenJumpActive");
				return false;
			}
#endif
			const auto previous = a_player->actorState1.meleeAttackState;
			auto       previousData = process->high->attackData;
			process->high->attackData = it->second;
			a_player->actorState1.meleeAttackState = RE::ATTACK_STATE_ENUM::kDraw;
			if (!a_player->NotifyAnimationGraph(a_power ? "TSW_JumpAttackHeavy" : "TSW_JumpAttackLight")) {
				a_player->actorState1.meleeAttackState = previous;
				process->high->attackData = previousData;
#ifdef TSW_STB_PORT
				a_player->SetGraphVariableBool(kJumpGraphGuard, false);
				REX::INFO("буфер прыжка: граф ещё не принял {}, повтор в той же воздушной фазе", a_power ? "силовую" : "лёгкую");
#else
				REX::INFO("удар в прыжке: граф не принял {} (нет патча tswjump в 0_master?)", a_power ? "силовой" : "легкий");
#endif
				return false;
			}
			g_jump = { true, a_power, Now(), 0 };
#ifdef TSW_STB_PORT
			g_jump.used = true;
			g_jump.phaseSince = g_jump.since;
			g_jump.attackData = it->second;
			ResetLandingMotion();
			g_jumpExitUntil.store(0);
			g_jumpDamage.store({ true, a_power });
			EldenCombo::Interrupt("удар в прыжке");
#endif
			if (g_settings.log) {
				REX::INFO("удар в прыжке: {}{} (данные атаки {})", a_power ? "силовой" : "легкий", a_pair ? " обеими руками" : "", key);
			}
			return true;
		}

		void EndJumpAttack(RE::PlayerCharacter* a_player, const char* a_why, bool a_reset, [[maybe_unused]] bool a_releaseMovement)
		{
			if (!g_jump.active) {
				return;
			}
			g_jump.active = false;
#ifdef TSW_STB_PORT
			g_jump.attackData.reset();
			a_player->SetGraphVariableBool(kJumpGraphGuard, false);
			g_jumpDamage.store({});
			g_jumpLanding.store(false);
			g_jumpExitUntil.store(Grounded(a_player) ? ::GetTickCount64() + 350 : 0);
			if (a_releaseMovement && g_landingMotion.load() && Grounded(a_player)) {
				g_landingReleaseWeight = g_landingWeight.load();
				g_landingReleaseTime = kLandingRelease;
			} else {
				ResetLandingMotion();
			}
			ClearLandingRequest();
			if (Grounded(a_player)) {
				g_jump.used = false;
			}
#endif
			if (a_reset && a_player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone) {
				using AttackStopHandle_t = bool (*)(void*, RE::Actor*);
				static const REL::Relocation<AttackStopHandle_t> attackStopHandle{ REL::ID(41733) };
				attackStopHandle(nullptr, a_player);
			}
			if (g_settings.log) {
				REX::INFO("удар в прыжке: конец — {} через {:.2f} с", a_why, Now() - g_jump.since);
			}
		}

#ifdef TSW_STB_PORT
		void TryQueuedAirAttack(RE::PlayerCharacter* a_player)
		{
			if (!g_queuedAirAttack.active) {
				return;
			}
			if (!JumpInputEnabled(a_player) || a_player->GetEquippedObject(false) != g_queuedAirAttack.right ||
			    a_player->GetEquippedObject(true) != g_queuedAirAttack.left) {
				g_queuedAirAttack = {};
				return;
			}
			if (g_queuedJump.active) {
				return;
			}
			const bool airborne = JumpAirborne(a_player);
			g_queuedAirAttack.sawAir |= airborne;
			if ((!airborne && g_queuedAirAttack.sawAir) || Now() >= g_queuedAirAttack.deadline || g_jump.used || g_jump.active) {
				if (g_settings.log) {
					REX::INFO("буфер прыжка: нажатие истекло в текущем прыжке");
				}
				g_queuedAirAttack = {};
				return;
			}
			if (airborne && Now() >= g_queuedAirAttack.nextTry && JumpAllowed(a_player)) {
				g_queuedAirAttack.nextTry = Now() + kStep;
				if (StartJumpAttack(a_player, g_queuedAirAttack.power, g_queuedAirAttack.pair)) {
					g_queuedAirAttack = {};
					g_pending = {};
				}
			}
		}

		bool HandleAirAttackInput(RE::PlayerCharacter* a_player, bool a_power, bool a_pair, bool a_down)
		{
			const bool airborne = JumpAirborne(a_player);
			const bool takeoff = !g_jump.active && !g_jump.used && Now() < g_jumpIntentUntil;
			if (!g_queuedJump.active && !airborne && !takeoff) {
				return false;
			}
			if (a_down && JumpInputEnabled(a_player) && (g_queuedJump.active || (!g_jump.used && !g_jump.active))) {
				// An airborne press remains an airborne intent even when the graph rejects its first attempt.
				g_pending = {};
				g_queuedAirAttack = { true, a_power, a_pair, airborne && !g_queuedJump.active,
				    Now() + 0.8f, 0.0f, a_player->GetEquippedObject(false), a_player->GetEquippedObject(true) };
				TryQueuedAirAttack(a_player);
			}
			return true;
		}

		struct JumpClip
		{
			bool ended;
			float time;
			JumpTiming timing;
			std::optional<RE::NiPoint2> velocity;
		};

		std::optional<JumpClip> ReadJumpClip(RE::PlayerCharacter* a_player, bool a_capturePhase)
		{
			RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
			if (!a_player->GetAnimationGraphManager(manager) || !manager) {
				return std::nullopt;
			}
			const RE::BSSpinLockGuard lock(manager->updateLock);
			if (manager->activeGraph >= manager->graphs.size()) {
				return std::nullopt;
			}
			const auto& graph = manager->graphs[manager->activeGraph];
			const auto root = graph ? graph->behaviorGraph : nullptr;
			if (!root || !root->activeNodes) {
				return std::nullopt;
			}
			for (const auto& info : *root->activeNodes) {
				const auto node = info.nodeClone;
				if (!node || *reinterpret_cast<const std::uintptr_t*>(node) != RE::VTABLE_hkbClipGenerator[0].address() ||
				    !node->name.c_str()) {
					continue;
				}
				const std::string_view name = node->name.c_str();
				if (g_jump.landing ? name.starts_with("STB_JumpAttackLand") :
				    name == "TSW_JumpAttackLight_Clip" || name == "TSW_JumpAttackHeavy_Clip") {
					const auto clip = static_cast<const RE::hkbClipGenerator*>(node);
					const auto control = clip->animationControl.get();
					const auto animation = control && control->binding ? control->binding->animation.get() : nullptr;
					if (!animation) {
						return std::nullopt;
					}
					const float time = std::clamp(clip->localTime, 0.0f, animation->duration);
					if (a_capturePhase) {
						std::lock_guard landingLock(g_landingLock);
						g_landingRequest = { &graph->characterInstance, time };
					}
					JumpClip result{ clip->atEnd || time >= animation->duration, time, ReadJumpTiming(*animation, name) };
					if (g_jump.landing) {
						// Use the derivative of the authored motion, not the difference between render updates.
						// Havok can present the same localTime twice, which used to alternate zero and high velocity.
						const float from = std::max(0.0f, time - kSourceFrame);
						const float to = std::min(animation->duration, time + kSourceFrame);
						const auto before = ReadJumpMotion(*animation, from);
						const auto after = ReadJumpMotion(*animation, to);
						if (before && after && to > from) {
							result.velocity = RE::NiPoint2{ (after->x - before->x) / (to - from), (after->y - before->y) / (to - from) };
						}
					}
					return result;
				}
			}
			return std::nullopt;
		}
#endif

		void UpdateJump(RE::PlayerCharacter* a_player, [[maybe_unused]] float a_delta)
		{
#ifdef TSW_STB_PORT
			const auto controller = a_player->GetCharController();
			const bool airborne = !Grounded(a_player);
			if (!g_jump.active) {
				if (g_landingReleaseTime > 0.0f) {
					if (!UseAttackMotion() || airborne || g_pending.active || g_queuedJump.active || a_player->IsStaggered() ||
					    a_player->IsDead() || a_player->IsBlocking() || Dodging(a_player) ||
					    a_player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone) {
						ResetLandingMotion();
					} else {
						g_landingReleaseTime = std::max(0.0f, g_landingReleaseTime - a_delta);
						g_landingWeight.store(g_landingReleaseWeight * SmoothStep(g_landingReleaseTime / kLandingRelease));
						if (g_landingReleaseTime == 0.0f) {
							ResetLandingMotion();
						}
					}
				}
				if (!airborne) {
					g_jump.used = false;
				}
				return;
			}
			bool guarded = false;
			if (!a_player->GetGraphVariableBool(kJumpGraphGuard, guarded) || !guarded) {
				if (!g_jump.guardWarned) {
					REX::WARN("удар в прыжке STB: переменная защиты графа сброшена в процессе атаки");
					g_jump.guardWarned = true;
				}
				a_player->SetGraphVariableBool(kJumpGraphGuard, true);
			}
			if (!g_jump.landing) {
				g_jump.grounded = !airborne;
				if (controller) {
					// Use the measured horizontal velocity at contact. Reinstating the last airborne velocity
					// after Skyrim has resolved the impact could produce a second horizontal impulse.
					RE::hkVector4 velocity;
					controller->GetLinearVelocityImpl(velocity);
					const float scale = RE::bhkWorld::GetWorldScale();
					if (scale > 0.0f) {
						g_jump.airVelocity = { velocity.quad.m128_f32[0] / scale, velocity.quad.m128_f32[1] / scale };
					}
				}
			}
			const bool ready = !g_jump.landing && !airborne;
			const auto clip = ReadJumpClip(a_player, ready);
			// Air and landing are phases of the same swing. Keep the full set of
			// contacts even while OAR switches clips or enters a recovery-only clip.
			if (g_jump.power && clip && clip->timing.hits && clip->timing.swings)
				g_jumpDamage.store({ true, true, clip->timing.hits, clip->timing.swings });
			const float elapsed = Now() - g_jump.phaseSince;
			g_jump.seenClip |= clip.has_value();
			if (g_jump.landing) {
				if (clip && a_delta > 0.0f) {
					g_jump.landingBlendTime += a_delta;
				}
				if (clip && clip->velocity && a_delta > 0.0f) {
					const auto velocity = *clip->velocity;
					const auto heading = a_player->data.angle.z;
					const auto sin = std::sin(heading);
					const auto cos = std::cos(heading);
					const float duration = (g_jump.power ? 6.0f : 5.0f) * kSourceFrame;
					const float blend = SmoothStep(g_jump.landingBlendTime / duration);
					const auto current = g_landingVelocity.load();
					const float weight = 1.0f - std::exp(-a_delta / 0.055f);
					const float targetX = velocity.x * cos + velocity.y * sin;
					const float targetY = -velocity.x * sin + velocity.y * cos;
					g_landingVelocity.store({ std::lerp(current.x, targetX, weight), std::lerp(current.y, targetY, weight) });
					// The controller can still be resolving the ground impact on its first frames.
					// Blend against the native requested velocity instead of replacing it abruptly.
					g_landingWeight.store(blend);
				}
				const bool exit = clip ? clip->ended : g_jump.seenClip;
				const auto controls = RE::PlayerControls::GetSingleton();
				const bool settled = g_jump.landingBlendTime >= (g_jump.power ? 5.0f : 4.0f) * kSourceFrame;
				const bool move = clip && settled && controls && controls->data.moveInputVec.Length() >= 0.3f && clip->time >= clip->timing.move;
				const bool jump = clip && settled && g_queuedJump.active && !airborne && clip->time >= clip->timing.jump;
				const bool attack = clip && (settled || clip->timing.phaseOffset > 0.0f) && g_pending.active && clip->time >=
				    (g_pending.kind == Kind::kHeavy ? clip->timing.heavy : g_pending.kind == Kind::kLeft ? clip->timing.left : clip->timing.light);
				if (clip && (jump || move || attack || exit) && a_player->NotifyAnimationGraph("TSW_JumpAttackEnd")) {
					EndJumpAttack(a_player, jump ? "cancelJump" : attack ? "cancelAttack" : move ? "cancelMove" : "доиграна анимация приземления",
					    true, move && !jump && !attack);
				} else if (!clip && (exit || elapsed > 0.35f)) {
					EndJumpAttack(a_player, exit ? "доиграна анимация приземления" : "клип приземления не найден", true);
					if (!exit) {
						a_player->NotifyAnimationGraph("JumpLand");
					}
				} else if (clip && exit) {
					if (g_jump.endSince < 0.0f) {
						g_jump.endSince = Now();
					} else if (Now() - g_jump.endSince > 0.35f) {
						EndJumpAttack(a_player, "граф не вышел из клипа приземления", true);
						a_player->NotifyAnimationGraph("JumpLand");
					}
				}
				return;
			}
			if (!clip && (g_jump.seenClip || elapsed > 0.35f)) {
				const bool grounded = g_jump.grounded || !airborne;
				EndJumpAttack(a_player, "граф вышел из прыжковой атаки", true);
				if (grounded) {
					a_player->NotifyAnimationGraph("JumpLand");
				}
				return;
			}
			if (!clip || !ready) {
				return;
			}
			const bool finished = clip->time >= clip->timing.hitEnd;
			const bool recovery = finished && clip->time >= clip->timing.phaseOffset;
			const bool swung = clip->time >= clip->timing.firstSwing;
			const char* event = g_jump.power ?
			    (recovery ? "STB_JumpAttackLandHeavyShort" : "STB_JumpAttackLandHeavy") :
			    (recovery ? "STB_JumpAttackLandLightShort" : "STB_JumpAttackLandLight");
			if (!finished) {
				const auto process = a_player->currentProcess;
				if (process && process->high && g_jump.attackData) {
					// Если воздушный клип уже достиг attackStop, наземные HitFrame всё равно получают данные исходного удара.
					process->high->attackData = g_jump.attackData;
					if (a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone) {
						a_player->actorState1.meleeAttackState = swung ? RE::ATTACK_STATE_ENUM::kSwing : RE::ATTACK_STATE_ENUM::kDraw;
					}
				}
			}
			g_landingVelocity.store({ g_jump.airVelocity.x, g_jump.airVelocity.y });
			g_landingWeight.store(0.0f);
			g_landingMotion.store(true);
			g_jumpLanding.store(true);
			if (a_player->NotifyAnimationGraph(event)) {
				g_jump.landing = true;
				g_jump.used = false;
				g_jump.seenClip = false;
				g_jump.phaseSince = Now();
				if (g_settings.log) {
					REX::INFO("удар в прыжке Bevy: {} фаза {:.2f} с, все окна пройдены {}, короткое восстановление {}", event, clip->time, finished, recovery);
				}
			} else {
				EndJumpAttack(a_player, "граф не принял клип приземления", true);
				a_player->NotifyAnimationGraph("JumpLand");
			}
#else
			// Если приземление прошло мимо графа, завершить атаку по состоянию игрока.
			if (!g_jump.active) {
				return;
			}
			const float elapsed = Now() - g_jump.since;
			if (elapsed > 0.15f && a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone) {
				EndJumpAttack(a_player, "удар доигран, поза падения", false);
			} else if (elapsed > kJumpMaxTime) {
				EndJumpAttack(a_player, "страховка по времени", true);
			} else if (elapsed > 0.15f && !a_player->IsInMidair() && !InJumpState(a_player)) {
				EndJumpAttack(a_player, "на земле", true);
			}
#endif
		}

		const RE::BGSAttackData* AttackData(RE::PlayerCharacter* a_player)
		{
			const auto process = a_player->currentProcess;
			return process && process->high ? process->high->attackData.get() : nullptr;
		}

		bool PowerAttack(RE::PlayerCharacter* a_player)
		{
			const auto data = AttackData(a_player);
			return data && data->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack);
		}

		bool DodgeInGraph(RE::PlayerCharacter* a_player)
		{
			static const RE::BSFixedString isDodging{ "RDF_IsDodging" };
			bool                           dodging = false;
#ifdef TSW_STB_PORT
			int legacyDodge = 0;
			if (a_player->GetGraphVariableInt("IsDodging", legacyDodge) && legacyDodge != 0) {
				return true;
			}
#endif
			return a_player->GetGraphVariableBool(isDodging, dodging) && dodging;
		}

		bool Dodging(RE::PlayerCharacter* a_player)
		{
#ifdef TSW_STB_PORT
			if (g_dodgeOpening || ::GetTickCount64() < g_dodgeRequestUntil) {
				return true;
			}
#endif
			return DodgeInGraph(a_player);
		}

		// замах, взмах, попадание: окно комбо еще не открыто
		bool BeforeWindow(RE::ATTACK_STATE_ENUM a_state)
		{
			using State = RE::ATTACK_STATE_ENUM;
			return a_state == State::kDraw || a_state == State::kSwing || a_state == State::kHit;
		}

		// идет удар ближнего боя (не лук, не удар щитом)
		bool InMelee(RE::ATTACK_STATE_ENUM a_state)
		{
			return a_state != RE::ATTACK_STATE_ENUM::kNone && a_state < RE::ATTACK_STATE_ENUM::kBash;
		}

		// действие актера напрямую (TESActionData::Process), как у RDF и NPC: направленную силовую выбирает движок по WASD
		bool PlayAction(RE::PlayerCharacter* a_player, RE::DEFAULT_OBJECT a_action)
		{
			const auto manager = RE::BGSDefaultObjectManager::GetSingleton();
			const auto action = manager ? manager->GetObject<RE::BGSAction>(a_action) : nullptr;
			if (!action) {
				return false;
			}
			const std::unique_ptr<RE::TESActionData> data(RE::TESActionData::Create());
			if (!data) {
				return false;
			}
			data->source = RE::NiPointer<RE::TESObjectREFR>(a_player);
			data->action = action;
			return data->Process();
		}

		// силовая не переходит в другие атаки — обрываем ее, как уворот (DodgeCancel)
		void CancelAttack(RE::PlayerCharacter* a_player)
		{
			a_player->NotifyAnimationGraph("attackStop");
			a_player->NotifyAnimationGraph("PowerAttackStop");
			using AttackStopHandle_t = bool (*)(void*, RE::Actor*);
			static const REL::Relocation<AttackStopHandle_t> attackStopHandle{ REL::ID(41733) };
			attackStopHandle(nullptr, a_player);
		}

#ifdef TSW_STB_PORT
		void InterruptForDefense(RE::PlayerCharacter* a_player, const char* a_reason, bool a_dodge)
		{
			g_spellPress = {};
			g_landingRoll = {};
			ClearQueuedJumpInput();
			if (!a_dodge) {
				ClearLandingDodge(true);
			}
			ResetLandingMotion();
			const auto state = a_player->GetAttackState();
			const bool pending = std::exchange(g_pending.active, false);
			const bool jump = g_jump.active;
			if (a_dodge) {
				g_stbPowerPressed = false;
			}
			EldenCombo::Interrupt(a_reason);
			if (jump) {
				const bool groundBeforeLandingClip = Grounded(a_player) && !g_jump.landing;
				EndJumpAttack(a_player, a_reason, false);
				a_player->NotifyAnimationGraph(groundBeforeLandingClip ? "JumpLand" : "TSW_JumpAttackEnd");
			}
			if (InMelee(state)) {
				CancelAttack(a_player);
			}
			if (jump || InMelee(state)) {
				RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
				if (a_player->GetAnimationGraphManager(manager) && manager && manager->activeGraph < manager->graphs.size()) {
					if (const auto& graph = manager->graphs[manager->activeGraph]) {
						const RE::BSAnimationGraphEvent event{ RE::BSFixedString{ "Collision_Cancel" }, a_player, {} };
						const auto source = graph->GetEventSource<RE::BSAnimationGraphEvent>();
						source->SendEvent(&event);
						if (jump && a_dodge) {
							const RE::BSAnimationGraphEvent unlocked{ RE::BSFixedString{ "STB_LockEnd" }, a_player, {} };
							source->SendEvent(&unlocked);
						}
					}
				}
			}
			if (g_settings.log && (InMelee(state) || pending)) {
				REX::INFO("отмена STB: {} — состояние {} -> {}, буфер {}", a_reason,
					static_cast<int>(state), static_cast<int>(a_player->GetAttackState()), pending ? "сброшен" : "пуст");
			}
		}

		bool PlayerDodgeEntry(RE::PlayerCharacter* player)
		{
			RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
			if (!player->GetAnimationGraphManager(manager) || !manager)
				return false;
			const RE::BSSpinLockGuard lock(manager->updateLock);
			if (manager->activeGraph >= manager->graphs.size())
				return false;
			const auto& graph = manager->graphs[manager->activeGraph];
			const auto root = graph ? graph->behaviorGraph : nullptr;
			if (!root || !root->activeNodes)
				return false;
			for (const auto& info : *root->activeNodes) {
				const auto node = info.nodeClone;
				if (node && *reinterpret_cast<const std::uintptr_t*>(node) == RE::VTABLE_hkbClipGenerator[0].address() &&
				    node->name.c_str() && DodgeEntryClip(node->name.c_str()))
					return true;
			}
			return false;
		}

		// Native attacks can enter 1HM without a player GraphNotify callback.
		// Set the capability on the player's own graph before input. Read from
		// the graph itself so a graph rebuild cannot leave a stale cached value.
		void SyncPlayerEntry(RE::PlayerCharacter* player, bool a_enabled, bool a_press)
		{
			if (!player || player != RE::PlayerCharacter::GetSingleton())
				return;
			const bool requested = a_enabled && UseAttackMotion() && !g_jump.active;
			bool active = false;
			bool present = player->GetGraphVariableBool(kPlayerEntry, active);
			const bool change = present && active != requested;
			const bool written = change && player->SetGraphVariableBool(kPlayerEntry, requested);
			if (EldenCombo::TraceEnabled()) {
				if (change)
					present = player->GetGraphVariableBool(kPlayerEntry, active);
				static int previous = -1;
				const int state = (int(requested) << 2) | (int(present) << 1) | int(active);
				if (a_press || state != previous) {
					previous = state;
					REX::INFO("вход атаки EC: t={} source={} requested={} written={} present={} active={}",
					    ::GetTickCount64(), a_press ? "press" : "update", requested, written, present, active);
				}
			}
		}

		void ObserveDodge(RE::PlayerCharacter* player, bool a_press = false)
		{
			const bool check = g_checkDodgeClip.exchange(false, std::memory_order_acquire);
			const bool enabled = EldenInput(player);
			SyncPlayerEntry(player, enabled, a_press);
			const bool graph = enabled && DodgeInGraph(player);
			// When JumpAttack is disabled the clip activation hook is not installed.
			g_dodgeOpening = enabled && !graph && (check || g_dodgeOpening || !g_settings.jumpAttack) &&
			                 UseAttackMotion() && PlayerDodgeEntry(player);
			const bool dodging = enabled && (graph || g_dodgeOpening || ::GetTickCount64() < g_dodgeRequestUntil);
			const bool startingRoll = g_landingRoll.active && !g_landingRoll.seen;
			const bool wasDodging = std::exchange(g_wasDodging, dodging || startingRoll);
			if (!wasDodging && dodging && !startingRoll)
				InterruptForDefense(player, g_dodgeOpening ? "уворот по клипу" : "уворот по состоянию графа", true);
			if (wasDodging != g_wasDodging && EldenCombo::TraceEnabled()) {
				int sync = 0;
				bool block = false;
				player->GetGraphVariableInt("iSyncSprintState", sync);
				player->GetGraphVariableBool("IsBlocking", block);
				REX::INFO("уворот EC: {}, клип входа {}, граф {}, спринт {}, запрос {}, sync {}, буфер {}, "
				    "t={} wantBlocking={} блок граф/актёр={}/{} ввод EC={}",
				    g_wasDodging ? "вход" : "выход", g_dodgeOpening, graph, player->IsSprinting(),
				    static_cast<bool>(player->playerFlags.isSprinting), sync, g_pending.active, ::GetTickCount64(),
				    static_cast<bool>(player->actorState2.wantBlocking), block, player->IsBlocking(), g_blockKeyHeld);
			}
		}

		// The input batch can precede PlayerUpdate, including a complete RMB tap.
		// Finish the previous action before recording either new mouse button.
		void BeforeCombatPress(RE::PlayerCharacter* player)
		{
			if (player && (g_checkDodgeClip.load() || !g_settings.jumpAttack))
				ObserveDodge(player, true);
			else if (player)
				SyncPlayerEntry(player, EldenInput(player), true);
		}

		bool QueueLandingDodge(RE::PlayerCharacter* a_player, const RE::BSFixedString& a_event)
		{
			if (!Grounded(a_player)) {
				return false;
			}
			if (!g_landingDodge.active) {
				const float now = Now();
				g_landingDodge = { true, false, a_event, now + 0.45f, now + kStep };
				g_dodgeRequestUntil = ::GetTickCount64() + 450;
				g_wasDodging = true;
				ClearQueuedJumpInput();
				g_pending = {};
				g_stbPowerPressed = false;
				// If the input arrives on the first frame of ground contact, allow the normal
				// transition to the landing clip first; the next player update will cancel it.
				if (!g_jump.active || g_jump.landing) {
					InterruptForDefense(a_player, "уворот после приземления", true);
				}
				REX::INFO("буфер уворота: {} после контакта с землёй", a_event.c_str());
			}
			return true;
		}
#endif

		void Buffer(RE::PlayerCharacter* a_player, Kind a_kind)
		{
			if (g_pending.active && g_settings.log) {
				REX::INFO("буфер: {} заменила ждущую {}", KindName(a_kind), KindName(g_pending.kind));
			}
			g_pending = { true, a_kind, false, false, Now(), 0.0f, 0, static_cast<int>(a_player->GetAttackState()) };
#ifdef TSW_STB_PORT
			g_pending.right = a_player->GetEquippedObject(false);
			g_pending.left = a_player->GetEquippedObject(true);
#endif
		}

		// действие удара этого вида: левой — удар левой движка, парный — двойная атака (со спринта — удар левой со спринта: граф
		// двойной атаки со спринта не знает, клип там — PairedRun)
		RE::DEFAULT_OBJECT ActionOf(RE::PlayerCharacter* a_player, Kind a_kind, bool a_sprint)
		{
			switch (a_kind) {
			case Kind::kHeavy:
				return RE::DEFAULT_OBJECT::kActionRightPowerAttack;
			case Kind::kLeft:
				return RE::DEFAULT_OBJECT::kActionLeftAttack;
			case Kind::kPaired:
				return a_sprint && PairedSame(a_player) ? RE::DEFAULT_OBJECT::kActionLeftAttack : RE::DEFAULT_OBJECT::kActionDualAttack;
			default:
				return RE::DEFAULT_OBJECT::kActionRightAttack;
			}
		}

		// Подать удар из буфера, когда можно. Не принял граф (уворот, шатание, переход еще идет) — пробуем, пока не пройдет BufferTime
		void TryPending(RE::PlayerCharacter* a_player)
		{
			const auto  state = a_player->GetAttackState();
			const float waited = Now() - g_pending.since;
			const char* kind = KindName(g_pending.kind);
			const bool  power = g_pending.kind == Kind::kHeavy;
#ifdef TSW_STB_PORT
			const auto ui = RE::UI::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			const auto camera = RE::PlayerCamera::GetSingleton();
			if (!ui || ui->GameIsPaused() || !map || !map->IsFightingControlsEnabled() ||
			    !camera || camera->IsInFirstPerson() || !EldenInput(a_player) ||
			    a_player->IsStaggered() || a_player->IsDead() || a_player->IsOnMount() ||
			    a_player->GetEquippedObject(false) != g_pending.right ||
			    a_player->GetEquippedObject(true) != g_pending.left) {
				g_pending.active = false;
				return;
			}
			if (Dodging(a_player) || g_jump.active || a_player->IsInMidair() ||
			    (g_settings.jumpAttack && JumpAirborne(a_player)) || state >= RE::ATTACK_STATE_ENUM::kBash) {
				if (g_settings.jumpAttack && !g_jump.active && JumpAirborne(a_player)) {
					g_pending = {};
				}
				return;
			}
#else
			if (Dodging(a_player) && !g_rdfMoment) {
				g_pending.active = false;
				if (g_settings.log) {
					REX::INFO("буфер: {} сброшена — уворот", kind);
				}
				return;
			}
#endif
			// блок обрывает серию: удар, нажатый до блока, после него не подаем (EldenCombo сбрасывает шаг)
			if (a_player->IsBlocking()
#ifdef TSW_STB_PORT
			    || g_blockKeyHeld
#endif
			) {
				g_pending.active = false;
				if (g_settings.log) {
					REX::INFO("буфер: {} сброшена — блок", kind);
				}
				return;
			}
#ifdef TSW_STB_PORT
			// Время ожидания замаха, заряда и конца уворота не расходует время повторных попыток.
			if (g_settings.buffer && (BeforeWindow(state) || state == RE::ATTACK_STATE_ENUM::kFollowThrough)) {
				g_pending.nextTry = Now() + kStep;
				return;
			}
			if (g_pending.readySince < 0.0f) {
				g_pending.readySince = Now();
			}
			const bool expired = Now() - g_pending.readySince > g_settings.bufferTime && g_pending.attempts > 0;
#else
			const bool expired = waited > g_settings.bufferTime;
#endif
			if (expired) {
				g_pending.active = false;
				if (g_settings.log) {
					REX::INFO("буфер: {} не подана за {:.2f} с, бросили (попыток {}, состояние атаки {})", kind, waited, g_pending.attempts,
						static_cast<int>(state));
				}
				return;
			}
			g_pending.nextTry = Now() + kStep;
			if (g_settings.buffer && BeforeWindow(state)) {
				return;  // ждем окна комбо
			}
			// окно комбо уже закрыто (AttackWinEnd -> kFollowThrough), граф до attackStop удар не возьмет, а движок атаку примет — ее тут
			// же снимет attackStop старого клипа, нажатие пропадет (заход 2026-11-22 22:02:38: «подана в 5», удара не было). Ждем конца
			// атаки (обычно 10–20 мс), подаем с нуля
			if (state == RE::ATTACK_STATE_ENUM::kFollowThrough) {
				return;
			}
			// Силовая из простоя, пока клип прошлой силовой гаснет (удар кончился или его оборвал бег): граф вошел бы в то же состояние
			// эхом, клип перемотался бы с файлом прошлого шага (заход 2026-11-22 22:09:57 — Heavy2 вместо заряженного Heavy1). Ждем
#ifndef TSW_STB_PORT
			if (power && EldenCombo::PowerClipFading(a_player)) {
				if (!g_pending.fadeLogged && g_settings.log) {
					g_pending.fadeLogged = true;
					REX::INFO("буфер: силовая ждет, пока погаснет клип прошлой силовой");
				}
				return;
			}
#endif
			// То же для любого удара из простоя: клип прошлого удара (то же состояние графа) еще гаснет — эхом сыграл бы его файл
			// (новая серия начиналась последним шагом, шаг 3 играл файл шага 2 — заход 2026-11-23 17:09:56 / 17:09:59). Ждем, но не
			// дольше kFadeWaitMax: клип, который не гаснет (чужой мод), не должен съесть нажатие
			const bool fading =
#ifdef TSW_STB_PORT
				power ? EldenCombo::PowerClipFading(a_player) :
#endif
				EldenCombo::AttackClipFading(a_player);
			if (fading && g_pending.fadeFrom >= 0.0f) {
				if (g_pending.fadeFrom == 0.0f) {
					g_pending.fadeFrom = Now();
				}
				if (Now() - g_pending.fadeFrom < kFadeWaitMax) {
					if (!g_pending.fadeLogged && g_settings.log) {
						g_pending.fadeLogged = true;
						REX::INFO("буфер: {} ждет, пока погаснет клип прошлого удара", kind);
					}
					return;
				}
				if (g_pending.fadeFrom > 0.0f && g_settings.log) {
					REX::WARN("буфер: клип прошлого удара не погас за {:.1f} с — {} подана как есть", kFadeWaitMax, kind);
				}
				g_pending.fadeFrom = -1.0f;   // больше не ждем этот удар
			} else if (g_pending.fadeFrom > 0.0f && g_settings.log) {
				REX::INFO("буфер: клип прошлого удара погас через {:.2f} с", Now() - g_pending.fadeFrom);
				g_pending.fadeFrom = -1.0f;   // лог один раз
			}
			// Из силовой в атаки ведут переходы патча tswblend (окно AttackWinStart..AttackWinEnd). Не принял граф три раза подряд
			// (старое поведение без патча) — силовую обрываем, как уворот
			const bool cancel = InMelee(state) && PowerAttack(a_player) && !g_pending.cancelled && g_pending.attempts >= 3;
			if (cancel) {
				CancelAttack(a_player);
				g_pending.cancelled = true;
			}
			++g_pending.attempts;
			EldenCombo::PrepareStep(g_pending.kind, g_pending.since);  // шаг комбо — до выбора клипа OAR
			// Удар из окна комбо — продолжение серии, а не новая атака со спринта: IDLE атак со спринта выбирают ее по IsSprinting, и
			// после RunLight буфер снова давал RunLight (заход 2026-11-21 02:40). Флаг спринта снимаем, кнопку спринта движок поднимет сам
			const bool sprinting = a_player->IsSprinting();
			if (sprinting && InMelee(state)) {
				a_player->actorState1.sprinting = 0;
				if (g_settings.log) {
					REX::INFO("буфер: {} из окна комбо — спринт снят, удар не со спринта", kind);
				}
			} else if (sprinting && power) {
				// Силовая со спринта у графа — только из атаки со спринта (AttackForwardSprint -> attackPowerStart_*Sprint, без окна),
				// как в ванили по удержанию: сначала атака, следом силовая
				PlayAction(a_player, RE::DEFAULT_OBJECT::kActionRightAttack);
				if (g_settings.log) {
					const auto first = AttackData(a_player);
					REX::INFO("буфер: силовая со спринта — сначала атака {}", first && first->event.c_str() ? first->event.c_str() : "не принята");
				}
			}
			const auto stateBefore = a_player->GetAttackState();
			const auto dataBefore = AttackData(a_player);
			PlayAction(a_player, ActionOf(a_player, g_pending.kind, a_player->IsSprinting()));
			const auto state2 = a_player->GetAttackState();
			const auto data = AttackData(a_player);
			const bool accepted = state2 != RE::ATTACK_STATE_ENUM::kNone && (state2 != stateBefore || data != dataBefore)
#ifdef TSW_STB_PORT
			                      && (!power || PowerAttack(a_player))
#endif
				;
			if (!accepted) {
#ifdef TSW_STB_PORT
				EldenCombo::RestoreRejectedAttack(a_player);
#endif
				return;
			}
#ifdef TSW_STB_PORT
			EldenCombo::TrackAcceptedAttack(a_player);
#endif
			if (g_pending.kind == Kind::kLight && g_pending.released) {
				PlayAction(a_player, RE::DEFAULT_OBJECT::kActionRightRelease);  // кнопку уже отпустили: сразу из замаха в удар
			}
			g_pending.active = false;
			if (g_settings.log) {
				const auto event = data && data->event.c_str() ? data->event.c_str() : "?";
				REX::INFO("буфер: {} {} через {:.2f} с (ждала в состоянии {}, подана в {}{}, попытка {})", kind, event, waited, g_pending.waitState,
					static_cast<int>(state), cancel ? ", силовая оборвана" : "", g_pending.attempts);
			}
		}

#ifdef TSW_STB_PORT
		bool StbHandlesPair(RE::PlayerCharacter* player)
		{
			const auto map = RE::ControlMap::GetSingleton();
			const auto events = RE::UserEvents::GetSingleton();
			return LeftStrikes(player) && map && events && GetModuleHandleW(L"STB.dll") &&
			       map->GetMappedKey(events->leftAttack.c_str(), RE::INPUT_DEVICE::kKeyboard) ==
			           static_cast<std::uint32_t>(g_settings.blockKey);
		}

		bool HasShield(RE::PlayerCharacter* player)
		{
			static const REL::Relocation<RE::TESObjectARMO*(RE::Actor*)> equippedShield{ REL::ID(37624) };
			return equippedShield(player) != nullptr;
		}
#endif

		// Блок парным оружием с клавиши блока (BlockKey), как мод Dual Wield Parrying в сборке STB: граф игрока блок с оружием в обеих
		// руках принимает (blockbehavior: DW1HM1HMBlockIdle / DW1HM1HMMovingBlockIdle — оружие крест-накрест), но движок по кнопке его
		// не ставит (у него с парой это удар левой). Пока клавиша зажата — blockStart, если блок не стоит и не идет удар или уворот
		// (нажали во время удара — блок встает после него, сбил удар по блоку — встает снова); отпустили — blockStop. Окно идеального
		// блока открывает принятый графом blockStart (src/PerfectBlock.cpp). Урон режет IsBlocking графа (Actor::GetBlocking 36927)
		struct DualBlock
		{
			bool  held{ false };
			bool  up{ false };       // граф поднял блок (IsBlocking)
			float since{ 0.0f };
			float nextTry{ 0.0f };
			int   sent{ 0 };         // сколько раз слали blockStart
#ifdef TSW_STB_PORT
			float catchUpUntil{ 0.0f };
			bool  keyDown{ false };
			float bashUntil{ 0.0f };
			bool  stbOwnsBlock{};
			bool  stopSprint{};
#endif
		} g_dualBlock;
		constexpr float kDualBlockStep = 0.05f;  // с между попытками поднять блок

		bool GraphBlocking(RE::PlayerCharacter* a_player)
		{
			static const RE::BSFixedString isBlocking{ "IsBlocking" };
			bool                           value = false;
			return a_player->GetGraphVariableBool(isBlocking, value) && value;
		}

		void TryDualBlock(RE::PlayerCharacter* a_player)
		{
#ifdef TSW_STB_PORT
			// SprintRootBehavior selects BlockBashSprint from iWantBlock on entry.
			// Keep the press local until the controller lands, then leave sprint first.
			if (Dodging(a_player)) {
				if (!g_dualBlock.stbOwnsBlock && StbHandlesPair(a_player)) {
					g_dualBlock.stbOwnsBlock = true;
					g_dualBlock.catchUpUntil = 0.0f;
				}
				g_dualBlock.nextTry = Now();
				return;
			}
			if (!Grounded(a_player)) {
				g_dualBlock.nextTry = Now();
				return;
			}
			if (g_dualBlock.stopSprint)
				StopBlockSprint(a_player);
#endif
			g_dualBlock.nextTry = Now() + kDualBlockStep;
			if (GraphBlocking(a_player)) {
				if (!g_dualBlock.up && g_settings.log) {
					REX::INFO("блок парным: поднят через {:.2f} с (blockStart отправлен {} раз)", Now() - g_dualBlock.since, g_dualBlock.sent);
				}
				g_dualBlock.up = true;
				return;
			}
			if (g_dualBlock.up && g_settings.log) {
				REX::INFO("блок парным: граф снял блок (удар, удар по блоку) — клавиша зажата, поднимаем снова");
			}
			g_dualBlock.up = false;
#ifdef TSW_STB_PORT
			if (g_dualBlock.stbOwnsBlock)
				return;
			// Хвост отменённого клипа ещё может прислать взмах до перехода графа.
			if (Now() < g_dualBlock.catchUpUntil && !Dodging(a_player) && InMelee(a_player->GetAttackState())) {
				InterruptForDefense(a_player, "блок X, хвост атаки");
			}
#endif
			if (a_player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone || Dodging(a_player) || g_jump.active) {
				return;
			}
			a_player->actorState2.wantBlocking = 1;
			a_player->NotifyAnimationGraph("blockStart");
			++g_dualBlock.sent;
		}

#ifdef TSW_STB_PORT
		bool BindingHeld(std::uint16_t a_code);

		// EC ведёт переход до выхода из блока. Нажатие спринта может прийти и после отпускания X.
		struct SprintAfterBlock
		{
			bool tracking{};
			bool jump{};
			bool airborne{};
			bool traceResult{};
			bool heldAtStart{};
			bool tracedInput{};
			std::uint64_t releasedAt{};
			bool landingTail{};

			void Finish(RE::PlayerCharacter* player, const char* reason)
			{
				tracking = false;
				if (!player || !releasedAt || (!heldAtStart && !tracedInput) || !EldenCombo::TraceEnabled())
					return;
				bool sprint = false;
				int sync = -1;
				player->GetGraphVariableBool("IsSprinting", sprint);
				player->GetGraphVariableInt("iSyncSprintState", sync);
				REX::INFO("спринт после блока EC: завершение {}, {} мс, ввод {}, запрос {}, wantBlock {}, блок {}, бег {}, граф {}, персонаж {}, sync {}, запас {:.1f}",
				    reason, ::GetTickCount64() - releasedAt, Held(), static_cast<bool>(player->playerFlags.isSprinting),
				    static_cast<bool>(player->actorState2.wantBlocking), GraphBlocking(player), player->IsRunning(),
				    sprint, player->IsSprinting(), sync, player->GetActorValue(RE::ActorValue::kStamina));
			}

			static bool OwnsExit() { return g_dualBlock.stopSprint && !g_dualBlock.stbOwnsBlock; }

			static bool Held()
			{
				const auto map = RE::ControlMap::GetSingleton();
				const auto events = RE::UserEvents::GetSingleton();
				if (!map || !events || !map->IsMovementControlsEnabled())
					return false;
				const auto key = [&](RE::INPUT_DEVICE device) { return map->GetMappedKey(events->sprint.c_str(), device); };
				const auto scan = key(RE::INPUT_DEVICE::kKeyboard);
				if (scan < 0xFF && BindingHeld(static_cast<std::uint16_t>(scan)))
					return true;
				const auto button = key(RE::INPUT_DEVICE::kMouse);
				if ((button < 8 || (button >= 256 && button < 264)) && BindingHeld(static_cast<std::uint16_t>(button | 256)))
					return true;
				const auto devices = RE::BSInputDeviceManager::GetSingleton();
				const auto pad = devices && devices->IsGamepadEnabled() ? devices->GetGamepad() : nullptr;
				const auto id = key(RE::INPUT_DEVICE::kGamepad);
				return pad && id != 0xFF && id != 0xFFFF && pad->IsPressed(id);
			}

			void Begin(RE::PlayerCharacter* player)
			{
				*this = {};
				if (!UseAttackMotion())
					return;
				heldAtStart = Held();
				jump = g_jump.active;
				tracking = OwnsExit() || (heldAtStart && (g_dualBlock.stopSprint || jump ||
				    InMelee(player->GetAttackState()) || EldenCombo::SprintAttackClipActive(player)));
				airborne = !Grounded(player);
				if (tracking && EldenCombo::TraceEnabled())
					REX::INFO("спринт после блока EC: вход {}, в воздухе {}, спринт зажат {}", jump ? "прыжок" : "блок", airborne, heldAtStart);
			}

			bool Defer(RE::PlayerCharacter* player)
			{
				if (std::exchange(traceResult, false) && player) {
					bool graph = false;
					int sync = 0;
					player->GetGraphVariableBool("IsSprinting", graph);
					player->GetGraphVariableInt("iSyncSprintState", sync);
					REX::INFO("спринт после блока EC: следующий кадр, граф {}, персонаж {}, sync {}, запрос {}",
					    graph, player->IsSprinting(), sync, static_cast<bool>(player->playerFlags.isSprinting));
				}
				if (player && g_dualBlock.held && g_dualBlock.stopSprint && UseAttackMotion()) {
					if (g_dualBlock.stbOwnsBlock && !Held())
						tracking = false;
					if (Dodging(player) || !Grounded(player))
						return false;
					StopBlockSprint(player);
					return true;
				}
				if (!tracking)
					return false;
				const auto controls = RE::PlayerControls::GetSingleton();
				const auto ui = RE::UI::GetSingleton();
				if (!player || !controls || controls->blockPlayerInput || !controls->sprintHandler ||
				    !controls->sprintHandler->inputEventHandlingEnabled || !ui || ui->GameIsPaused() ||
				    !UseAttackMotion() || Dodging(player) || g_jump.active || player->IsSwimming() || player->IsOnMount() ||
				    player->IsSneaking() || player->IsDead() || player->IsStaggered() ||
				    player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone) {
					Finish(player, "другое действие или управление недоступно");
					return false;
				}
				const auto now = ::GetTickCount64();
				if (releasedAt && now - releasedAt >= 800) {
					Finish(player, "истекло ожидание выхода");
					return false;
				}
				// Отслеживаем сам блок, а запрос берём с устройства в текущем кадре.
				// После выхода без нажатой клавиши все дальнейшие нажатия ведёт штатный обработчик.
				const bool blocking = player->IsBlocking() || GraphBlocking(player);
				if (!Held()) {
					if (!OwnsExit() || !blocking)
						Finish(player, "клавиша отпущена");
					return false;
				}
				if (!heldAtStart && !tracedInput && releasedAt && EldenCombo::TraceEnabled()) {
					tracedInput = true;
					REX::INFO("спринт после блока EC: клавиша зажата, от отпускания блока {} мс, блок активен {}, запрос {}",
					    now - releasedAt, blocking, static_cast<bool>(player->playerFlags.isSprinting));
				}
				if (!Grounded(player)) {
					// Only a press that began in the air can survive release before landing.
					if (!airborne)
						Finish(player, "новый прыжок");
					return false;
				}
				airborne = false;
				if (g_dualBlock.held)
					return false;
				if (player->actorState2.wantBlocking)
					return g_dualBlock.stopSprint;

				bool sprint = false;
				if (!player->GetGraphVariableBool("IsSprinting", sprint) ||
				    player->IsOverEncumbered() || player->GetActorValue(RE::ActorValue::kStamina) <= 0.f) {
					Finish(player, "граф, перегруз или выносливость");
					return false;
				}
				// JumpLand can re-enter sprint while the block is blending out.
				// Those flags belong to the outgoing clip, not to the new Shift.
				// Let STB/TDM see the exit, but do not consume the held input on
				// that transient match. The first real request is still one-shot.
				const bool physical = player->IsSprinting();
				if (jump && OwnsExit() && blocking && (sprint || physical))
					landingTail = true;
				// TDM accepts IsBlocking as movement. Do not send SprintStart to the
				// outgoing block: it can set iSyncSprintState without starting sprint.
				if (blocking)
					return !sprint && !physical;
				if (sprint || physical) {
					if (sprint && physical && (!landingTail || now - releasedAt >= 350))
						Finish(player, "спринт уже активен");
					return false;
				}
				if (!player->IsRunning() || controls->data.prevMoveVec.y <= 0.f)
					return false;

				int sync = 0;
				if (!player->GetGraphVariableInt("iSyncSprintState", sync))
					return false;
				traceResult = EldenCombo::TraceEnabled();
				if (traceResult)
					REX::INFO("спринт после блока EC: выход {}, запрос {}, sync {}, {} мс, {}, спринт в блоке {}",
					    jump ? "прыжка" : "удара", static_cast<bool>(player->playerFlags.isSprinting), sync, now - releasedAt,
					    heldAtStart ? "удержание" : "новое нажатие", landingTail);
				// The block may already have consumed a start before key-up. Restore
				// the held request once, leaving the decision to STB and TDM.
				if (sync > 0)
					player->SetGraphVariableInt("iSyncSprintState", 0);
				player->playerFlags.isSprinting = true;
				tracking = false;
				return false;
			}
		} g_blockSprint;
#endif

		void StartDualBlock(RE::PlayerCharacter* a_player)
		{
			if (g_dualBlock.held) {
				return;
			}
			g_dualBlock = { true, false, Now(), 0.0f, 0 };
#ifndef TSW_STB_PORT
			DualSpin::SetDualBlock(true);
#endif
#ifdef TSW_STB_PORT
			const bool cancel = InMelee(a_player->GetAttackState()) || g_jump.active;
			// UltimateDodge owns both edges of queued blocks, including the minimum
			// hold. Raising early here would hide its firstRaise and cause an immediate release.
			g_dualBlock.stbOwnsBlock = StbHandlesPair(a_player) && (!cancel || Dodging(a_player));
			g_dualBlock.stopSprint = g_jump.active || !HasShield(a_player);
			g_blockSprint.Begin(a_player);
			// InterruptForDefense itself can send JumpLand on the first frame of contact.
			if (g_jump.active && Grounded(a_player))
				StopBlockSprint(a_player);
			if (cancel && !g_dualBlock.stbOwnsBlock) {
				g_dualBlock.catchUpUntil = Now() + 0.25f;
			}
			if (EldenCombo::TraceEnabled())
				REX::INFO("блок EC: обработчик {}, уворот {}, на земле {}, выход из спринта {}",
				    g_dualBlock.stbOwnsBlock ? "STB" : "EC", Dodging(a_player), Grounded(a_player), g_dualBlock.stopSprint);
			InterruptForDefense(a_player, "блок X");
#else
			if (g_pending.active && g_settings.log) {
				REX::INFO("буфер: {} сброшена — блок", KindName(g_pending.kind));
			}
			g_pending.active = false;
#endif
			if (g_settings.log) {
				REX::INFO("блок парным: клавиша нажата (состояние атаки {})", static_cast<int>(a_player->GetAttackState()));
			}
			TryDualBlock(a_player);
		}

		void StopDualBlock(RE::PlayerCharacter* a_player, const char* a_why)
		{
			if (!g_dualBlock.held) {
				return;
			}
			g_dualBlock.held = false;
#ifdef TSW_STB_PORT
			if (g_blockSprint.tracking)
				g_blockSprint.releasedAt = ::GetTickCount64();
			g_dualBlock.bashUntil = 0.0f;
			if (g_dualBlock.stbOwnsBlock) {
				if (g_settings.log)
					REX::INFO("блок парным: отпускание ведёт STB — {}, держали {:.2f} с", a_why, Now() - g_dualBlock.since);
				return;
			}
#else
			DualSpin::SetDualBlock(false);
#endif
			a_player->actorState2.wantBlocking = 0;
			if (GraphBlocking(a_player)) {
				a_player->NotifyAnimationGraph("blockStop");
			}
			if (g_settings.log) {
				REX::INFO("блок парным: опущен — {}, держали {:.2f} с", a_why, Now() - g_dualBlock.since);
			}
		}

		void UpdateDualBlock(RE::PlayerCharacter* a_player)
		{
			if (!g_dualBlock.held) {
				return;
			}
#ifdef TSW_STB_PORT
			if (!EldenInput(a_player)) {
#else
			if (!EldenPair(a_player)) {
#endif
				StopDualBlock(a_player, "сменилось оружие");
			} else if (Now() >= g_dualBlock.nextTry) {
				TryDualBlock(a_player);
			}
		}

		// Атака после уворота: RDF сам копит нажатия во время уворота и на выходе подает движку атаку правой (ЛКМ; удержанная —
		// силовую правой) или левой (ПКМ). У пары одноручного раскладка другая — подаем свой удар в тот же момент (DualSpin зовет
		// это вместо атаки RDF): ЛКМ — парная серия, ПКМ — силовая правой. Не пара — решает DualSpin, как раньше
#ifndef TSW_STB_PORT
		int RdfAttack(int a_attack)
		{
			const auto player = RE::PlayerCharacter::GetSingleton();
			if (!player || !EldenPair(player) || g_jump.active || g_dualBlock.held) {
				return -1;
			}
			const Kind kind = a_attack == 1 || a_attack == 2 ? Kind::kPaired : Kind::kHeavy;
			Buffer(player, kind);
			g_rdfMoment = true;
			TryPending(player);
			g_rdfMoment = false;
			const bool accepted = !g_pending.active && player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone;
			if (g_settings.log) {
				REX::INFO("после уворота: атака RDF {} -> {} {}", a_attack, KindName(kind),
					accepted ? "подана" : g_pending.active ? "ждет в буфере" : "не принята");
			}
			return accepted ? 1 : 0;
		}

#endif

		// Удар левой от ПКМ у пары одноручного. Двумя одноручными движок сам ждет второе нажатие (CheckForDualAttackInput 41339: ЛКМ +
		// ПКМ — раскрутка DualSpin), потом HandleLeftAttackEvent (41361) на нажатии зовет DoAction(удар левой) по +0xCB. Вместо него —
		// наш удар через буфер: левой (LeftLight класса в левой) или парный у двух мечей. Блок с клавиши (BlockKey) идет как был
		struct LeftAttackAction
		{
			static void thunk(RE::PlayerControls* a_controls, std::int32_t a_action, std::int32_t a_arg)
			{
				const auto player = RE::PlayerCharacter::GetSingleton();
				if (g_rmbMouse && a_action == static_cast<std::int32_t>(RE::DEFAULT_OBJECT::kActionLeftAttack) && LeftStrikes(player)) {
					Buffer(player, PairedSame(player) ? Kind::kPaired : Kind::kLeft);
					TryPending(player);
					return;
				}
				func(a_controls, a_action, a_arg);
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

#ifdef TSW_STB_PORT
		bool OwnsBlockKey(RE::PlayerCharacter* a_player)
		{
			const auto camera = RE::PlayerCamera::GetSingleton();
			return g_settings.blockKey > 0 && camera && !camera->IsInFirstPerson() && EldenInput(a_player);
		}

		void TryStbBash(RE::PlayerCharacter* a_player)
		{
			if (g_dualBlock.bashUntil == 0.0f) {
				return;
			}
			if (Now() >= g_dualBlock.bashUntil || !EldenPair(a_player) || !g_dualBlock.keyDown || Dodging(a_player)) {
				g_dualBlock.bashUntil = 0.0f;
				return;
			}
			if (a_player->GetAttackState() != RE::ATTACK_STATE_ENUM::kNone || !GraphBlocking(a_player)) {
				return;
			}
			const auto controls = RE::PlayerControls::GetSingleton();
			if (!controls) {
				return;
			}
			g_dualBlock.bashUntil = 0.0f;
			a_player->actorState2.wantBlocking = 1;
			// Экшен клавиши баша STB. Условия IDLE выбирают bashStart при поднятом блоке.
			static const REL::Relocation<void(RE::PlayerControls*, RE::DEFAULT_OBJECT, std::int32_t)> doAction{ REL::ID(41271) };
			doAction(controls, RE::DEFAULT_OBJECT::kActionRightAttack, kRight);
			if (a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kBash) {
				doAction(controls, RE::DEFAULT_OBJECT::kActionRightRelease, kRight);
				REX::INFO("баш STB: X + ЛКМ, парный bashStart");
			} else {
				REX::INFO("баш STB: действие отклонено, состояние {}", static_cast<int>(a_player->GetAttackState()));
				if (InMelee(a_player->GetAttackState())) {
					InterruptForDefense(a_player, "граф отклонил баш из блока");
				}
			}
		}

		void UpdateStbBlockKey(RE::PlayerCharacter* a_player, std::optional<bool> a_pressed = std::nullopt)
		{
			const auto input = RE::BSInputDeviceManager::GetSingleton();
			const auto keyboard = input ? input->GetKeyboard() : nullptr;
			const auto ui = RE::UI::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			const bool enabled = OwnsBlockKey(a_player) && keyboard && ui && !ui->GameIsPaused() &&
			                     map && map->IsFightingControlsEnabled() && g_settings.blockKey < 0x100;
			const bool keyDown = enabled && a_pressed.value_or((keyboard->curState[g_settings.blockKey] & 0x80) != 0);
			const bool pendingBlock = enabled && g_dualBlock.held && !Dodging(a_player) &&
			                          Now() < g_dualBlock.catchUpUntil && !GraphBlocking(a_player);
			const bool pressed = keyDown || pendingBlock;
			g_blockKeyHeld = pressed;
			if (!keyDown) {
				g_dualBlock.bashUntil = 0.0f;
			}
			if (pressed && !g_dualBlock.held) {
				REX::INFO("блок STB: физическая кнопка {:#x} нажата", g_settings.blockKey);
				StartDualBlock(a_player);
			} else if (!pressed && g_dualBlock.held) {
				StopDualBlock(a_player, "клавиша блока отпущена");
			}
			g_dualBlock.keyDown = keyDown;
		}

		bool MouseHeld(std::uint32_t a_button)
		{
			const auto devices = RE::BSInputDeviceManager::GetSingleton();
			const auto mouse = devices ? devices->GetMouse() : nullptr;
			return mouse && !mouse->notInitialized && a_button < 8 &&
			       (mouse->dInputNextState.rgbButtons[a_button] & 0x80) != 0;
		}

		bool BindingHeld(std::uint16_t a_code)
		{
			if (a_code >= 256)
				return MouseHeld(a_code - 256);
			const auto devices = RE::BSInputDeviceManager::GetSingleton();
			const auto keyboard = devices ? devices->GetKeyboard() : nullptr;
			return keyboard && a_code < 255 && (keyboard->curState[a_code] & 0x80) != 0;
		}

		void SetBinding(RE::ControlMap::InputContext& a_context, RE::INPUT_DEVICE a_device,
		    const RE::BSFixedString& a_event, std::uint16_t a_key)
		{
			auto& mappings = a_context.deviceMappings[a_device];
			for (auto& m : mappings) {
				if (m.eventID != a_event)
					continue;
				if (m.inputKey != a_key) {
					m.inputKey = a_key;
					std::stable_sort(mappings.begin(), mappings.end(), [](const auto& a, const auto& b) {
						return a.inputKey != b.inputKey ? a.inputKey < b.inputKey : a.modifier < b.modifier;
					});
				}
				return;
			}
		}

		// The engine and STB both read Left Attack/Block. Route the spell through the original handler,
		// including held frames and release. While in this mode X is polled only by UpdateStbBlockKey.
		void SyncBindings(RE::PlayerCharacter* a_player, RE::ControlMap::InputContext& a_context,
		    const RE::BSFixedString& a_left, bool a_regularPower)
		{
			using namespace Spellsword;
			const bool active = SpellGrip(a_player);
			auto opt = requested.load();
			static Options lastRequest;
			const bool changed = opt != lastRequest;
			if (!g_refreshBindings && active == g_spellActive && !changed &&
			    (active || a_regularPower == g_stbMouseDetached))
				return;
			if (changed && active && g_spellActive &&
			    (MouseHeld(g_rmbButton) || MouseHeld(g_spellAttackButton) ||
			     (g_spellOptions.separate && BindingHeld(g_spellOptions.key)) || (opt.separate && BindingHeld(opt.key))))
				return;

			using Device = RE::INPUT_DEVICE;
			std::uint32_t busy = 0;
			for (auto device : { Device::kKeyboard, Device::kMouse }) {
				for (const auto& m : a_context.deviceMappings[device]) {
					if (m.eventID == a_left) {
						if (device == Device::kKeyboard && !g_spellActive)
							g_originalKeyboardKey = m.inputKey;
						if (device == Device::kMouse && !g_stbMouseDetached) {
							g_originalMouseKey = m.inputKey;
							if (m.inputKey < 8 || (m.inputKey >= 256 && m.inputKey < 264))
								g_rmbButton = m.inputKey & 0xFF;
						}
						continue;
					}
					if (m.inputKey == 0xFF || m.inputKey == 0xFFFF)
						continue;
					const auto code = static_cast<std::uint16_t>(device == Device::kMouse ? (m.inputKey | 256) : m.inputKey);
					if (const int index = Index(code); index >= 0)
						busy |= 1u << index;
				}
			}
			if (const int block = Index(static_cast<std::uint16_t>(g_settings.blockKey)); block >= 0)
				busy |= 1u << block;
			if (const int rmb = Index(static_cast<std::uint16_t>(256 + g_rmbButton)); rmb >= 0)
				busy |= 1u << rmb;
			occupied.store(busy);
			lastRequest = opt;
			const int slot = Index(opt.key);
			const bool taken = slot < 0 || (busy & (1u << slot));
			conflict.store(taken);
			if (taken)
				opt.separate = 0;
			const bool separate = active && opt.separate;
			const bool usePower = a_regularPower || separate;
			const std::uint16_t keyboard = !active ? g_originalKeyboardKey :
			    separate && opt.key < 256 ? opt.key : 0xFF;
			const std::uint16_t mouse = !usePower ? g_originalMouseKey :
			    separate && opt.key >= 256 ? static_cast<std::uint16_t>((g_originalMouseKey & 0x100) | (opt.key - 256)) : 0xFF;
			SetBinding(a_context, Device::kKeyboard, a_left, keyboard);
			SetBinding(a_context, Device::kMouse, a_left, mouse);
			if (active != g_spellActive || (active && opt != g_spellOptions)) {
				g_spellPress = {};
				g_pending = {};
				g_queuedAirAttack = {};
				g_stbPowerPressed = false;
				g_rmbHeld = MouseHeld(g_rmbButton);
				if (g_settings.log)
					REX::INFO("спеллсворд: {}, клавиша {}, удержание {} мс",
					    !active ? "выход" : separate ? "отдельная клавиша" : "стандартная", opt.key, opt.delay);
			}
			g_spellActive = active;
			g_spellOptions = opt;
			g_stbMouseDetached = usePower;
			g_refreshBindings = false;
		}

		// STB опрашивает Left Attack/Block непосредственно по ControlMap. Для силовой
		// снимаем с этого действия кнопку мыши и читаем её физическое состояние сами.
		struct MousePowerInput : RE::BSTEventSink<RE::InputEvent*>
		{
			RE::BSEventNotifyControl ProcessEvent(RE::InputEvent* const* a_events, RE::BSTEventSource<RE::InputEvent*>*) override
			{
				const auto ui = RE::UI::GetSingleton();
				const auto map = RE::ControlMap::GetSingleton();
				if (!g_stbMouseDetached || !a_events || !ui || ui->GameIsPaused() || !map || !map->IsFightingControlsEnabled()) {
					return RE::BSEventNotifyControl::kContinue;
				}
				for (auto event = *a_events; event; event = event->next) {
					const auto button = event->AsButtonEvent();
					if (!button || button->device.get() != RE::INPUT_DEVICE::kMouse || !button->IsDown()) {
						continue;
					}
					const auto id = button->GetIDCode();
					if (id == static_cast<std::uint32_t>(g_rmbButton) || id == static_cast<std::uint32_t>(0x100 + g_rmbButton)) {
						BeforeCombatPress(RE::PlayerCharacter::GetSingleton());
						g_stbPowerPressed = true;
					}
				}
				return RE::BSEventNotifyControl::kContinue;
			}
		} g_mousePowerInput;

		void UpdateStbMousePower(RE::PlayerCharacter* a_player)
		{
			if (!g_settings.rmbPower) {
				return;
			}
			const auto map = RE::ControlMap::GetSingleton();
			const auto events = RE::UserEvents::GetSingleton();
			if (!map || !events) {
				return;
			}
			const auto context = map->controlMap[RE::UserEvents::INPUT_CONTEXT_ID::kGameplay];
			if (!context) {
				return;
			}
			const auto camera = RE::PlayerCamera::GetSingleton();
			SyncBindings(a_player, *context, events->leftAttack,
			    camera && !camera->IsInFirstPerson() && (EldenGrip(a_player) || EldenPair(a_player)));
			const bool usePower = g_stbMouseDetached;
			const bool pressed = MouseHeld(g_rmbButton);
			const bool down = g_stbPowerPressed.exchange(false) || (pressed && !g_rmbHeld);
			// A second Down also ends the old press when Up and Down share a frame.
			// Close only the active charge. The new press can still queue the next hit.
			if (usePower && (down || !pressed))
				EldenCombo::EndHeavyPress();
			g_rmbHeld = pressed;
			const auto ui = RE::UI::GetSingleton();
			if (g_spellActive && (!ui || ui->GameIsPaused() || !map->IsFightingControlsEnabled() ||
			    a_player->IsDead() || a_player->IsStaggered() || a_player->IsOnMount())) {
				g_spellPress = {};
				return;
			}
			if (!usePower || !down || !ui || ui->GameIsPaused() || !map->IsFightingControlsEnabled()) {
				return;
			}
			if (g_blockKeyHeld) {
				return;
			}
			if (g_settings.jumpAttack && HandleAirAttackInput(a_player, true, false, true)) {
				return;
			}
			Buffer(a_player, Kind::kHeavy);
		}

		void SpellWeaponInput(RE::PlayerCharacter* a_player, RE::ButtonEvent* a_event)
		{
			using Spellsword::Attack;
			UpdateStbBlockKey(a_player);
			const auto ui = RE::UI::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			if (g_blockKeyHeld || !ui || ui->GameIsPaused() || !map || !map->IsFightingControlsEnabled() ||
			    a_player->IsStaggered() || a_player->IsDead() || a_player->IsOnMount()) {
				g_spellPress = {};
				return;
			}
			if (a_event->IsDown())
				g_spellAttackButton = a_event->GetIDCode() & 0xFF;
			const auto attack = g_spellOptions.separate ?
			    (a_event->IsDown() ? Attack::light : Attack::none) :
			    g_spellPress.Sample(a_event->IsDown(), a_event->IsPressed(), a_event->HeldDuration(), g_spellOptions.delay);
			if (attack == Attack::none)
				return;
			const bool power = attack == Attack::heavy;
			if (g_settings.jumpAttack && HandleAirAttackInput(a_player, power, false, true))
				return;
			Buffer(a_player, power ? Kind::kHeavy : Kind::kLight);
			g_pending.released = !power;
			TryPending(a_player);
		}
#endif

		struct ProcessButton
		{
			static void thunk(RE::AttackBlockHandler* a_this, RE::ButtonEvent* a_event, RE::PlayerControlsData* a_data)
			{
				const auto player = RE::PlayerCharacter::GetSingleton();
				const auto events = RE::UserEvents::GetSingleton();
				const bool mouse = a_event && a_event->device.get() == RE::INPUT_DEVICE::kMouse;
#ifdef TSW_STB_PORT
				if (a_event && a_event->IsDown())
					BeforeCombatPress(player);
				if (a_event && a_event->device.get() == RE::INPUT_DEVICE::kKeyboard && OwnsBlockKey(player) &&
				    a_event->GetIDCode() == static_cast<std::uint32_t>(g_settings.blockKey)) {
					UpdateStbBlockKey(player, a_event->IsPressed());
					return;
				}
#else
				// клавиша блока на клавиатуре: зажата ли (blockStart от нее пропускаем)
				if (a_event && events && a_event->device.get() == RE::INPUT_DEVICE::kKeyboard && a_event->QUserEvent() == events->leftAttack) {
					g_blockKeyHeld = a_event->IsPressed();
				}
#endif
#ifdef TSW_STB_PORT
				if (const auto camera = RE::PlayerCamera::GetSingleton(); camera && camera->IsInFirstPerson()) {
					func(a_this, a_event, a_data);
					return;
				}
#endif
				const bool pair = player && EldenPair(player);
#ifdef TSW_STB_PORT
				if (a_event && events && SpellGrip(player)) {
					if (mouse && g_spellActive && a_event->QUserEvent() == events->rightAttack) {
						SpellWeaponInput(player, a_event);
						return;
					}
					// Left Attack/Block is the spell in both layouts, including the release event.
					func(a_this, a_event, a_data);
					return;
				}
				if (events && a_event && a_event->QUserEvent() == events->rightAttack && EldenInput(player)) {
					UpdateStbBlockKey(player);
					if (Dodging(player)) {
						if (g_queuedJump.afterRoll) {
							HandleAirAttackInput(player, false, pair, a_event->IsDown());
							return;
						}
						if (a_event->IsDown() && !g_blockKeyHeld) {
							Buffer(player, pair ? Kind::kPaired : Kind::kLight);
							g_pending.released = true;
						}
						return;
					}
					if (pair && g_blockKeyHeld) {
						if (a_event->IsDown() && g_dualBlock.keyDown) {
							g_dualBlock.bashUntil = Now() + 0.30f;
							TryStbBash(player);
						}
						return;
					}
					if (g_blockKeyHeld && !GraphBlocking(player)) {
						return;
					}
				}
#endif
				const bool fists = player && EldenFists(player);
				// удар в прыжке: ЛКМ — легкий (у пары одноручного — обеими руками), ПКМ мыши — силовой (у пары — правой, у кулаков — обоими);
				// пока он идет, кнопки атаки в воздухе ничего не делают
				if (g_settings.jumpAttack && a_event && events && player && (EldenGrip(player) || pair || fists)) {
					const bool lmb = a_event->QUserEvent() == events->rightAttack;
					const bool rmb = (g_settings.rmbPower || pair || fists) && mouse && a_event->QUserEvent() == events->leftAttack;
#ifdef TSW_STB_PORT
					if ((lmb || rmb) && HandleAirAttackInput(player, rmb, pair && lmb, a_event->IsDown())) {
						return;
					}
					if ((lmb || rmb) && g_jump.active) {
						if (Grounded(player) && a_event->IsDown() && !g_blockKeyHeld) {
							Buffer(player, lmb ? (pair ? Kind::kPaired : Kind::kLight) : (fists ? Kind::kLeft : Kind::kHeavy));
							g_pending.released = lmb;
						}
						return;
					}
#else
					if ((lmb || rmb) && g_jump.active) {
						return;
					}
					if ((lmb || rmb) && a_event->IsDown() && JumpAllowed(player)) {
						g_pending.active = false;
						if (StartJumpAttack(player, rmb, pair && lmb)) {
							return;
						}
					}
#endif
				}
				// Пара одноручного (решение 2026-11-23): ЛКМ — парная серия обоими (двойная атака движка; у пары разного типа — серия
				// [Paired] Mixed), ПКМ — силовая правой, клавиша блока — блок парным оружием крест-накрест (DW1HM1HMBlockIdle ванили,
				// как Dual Wield Parrying). Ни одно из этих нажатий движку не идет: у него ПКМ — удар левой, блок — тоже удар левой,
				// ЛКМ + ПКМ — раскрутка DualSpin (у пары ее больше нет)
				if (pair && a_event && events && a_event->QUserEvent() == events->rightAttack) {
					if (a_event->IsDown()) {
						Buffer(player, Kind::kPaired);
						TryPending(player);
					}
					return;
				}
				if (pair && a_event && events && !mouse && a_event->device.get() == RE::INPUT_DEVICE::kKeyboard &&
					a_event->QUserEvent() == events->leftAttack) {
					if (a_event->IsDown()) {
						StartDualBlock(player);
					} else if (a_event->IsUp()) {
						StopDualBlock(player, "клавиша отпущена");
					}
					return;
				}
				// ПКМ с мыши: силовая на нажатии через буфер, событие дальше не идет (блок — «Left Attack/Block» с клавиатуры, его не трогаем)
			const bool rightMousePower = g_settings.rmbPower && (EldenGrip(player) || pair);
				if (rightMousePower && a_event && events && mouse && a_event->QUserEvent() == events->leftAttack) {
#ifdef TSW_STB_PORT
				if (g_stbMouseDetached) {
					return;
				}
#endif
					g_rmbHeld = a_event->IsPressed();  // заряд силовой: держат ли ПКМ (запасной признак, см. HeavyHeld)
					if (a_event->IsDown()) {
						// кнопка мыши силовой: номер в DirectInput (у мыши idCode — номер кнопки, в ControlMap бывает +0x100)
						const auto id = a_event->GetIDCode();
						g_rmbButton = static_cast<int>(id >= 0x100 ? id - 0x100 : id);
						Buffer(player, Kind::kHeavy);
						TryPending(player);
					}
					return;
				}
#ifdef TSW_STB_PORT
				// Не отдавать удержание в AttackControl STB: он сам запускает силовую
				// и повторяет её в окне независимо от задержек AttackBlockHandler.
				if (g_settings.lmbNoHold && mouse && events && a_event->QUserEvent() == events->rightAttack &&
				    EldenInput(player) && !player->actorState2.wantBlocking && !player->IsBlocking()) {
					if (a_event->IsDown()) {
						Buffer(player, Kind::kLight);
						g_pending.released = true;
						TryPending(player);
					}
					return;
				}
#endif
				// ЛКМ во время удара до окна комбо (или во время силовой): ждет в буфере
				if (g_settings.buffer && a_event && events && a_event->QUserEvent() == events->rightAttack && EldenInput(player)) {
					const auto state = player->GetAttackState();
					if (a_event->IsDown() && InMelee(state) && (BeforeWindow(state) || PowerAttack(player))) {
						Buffer(player, Kind::kLight);
						g_swallowLmbUp = true;
						TryPending(player);
						return;
					}
					if (g_swallowLmbUp && !a_event->IsDown() && !a_event->IsUp()) {
						return;  // удержание буферного нажатия
					}
					if (a_event->IsUp() && g_swallowLmbUp) {
						g_swallowLmbUp = false;
						if (g_pending.active && g_pending.kind == Kind::kLight) {
							g_pending.released = true;
							return;
						}
						// удар уже подан: отпускание — движку, замах переходит в удар
					}
					if (a_event->IsDown()) {
						EldenCombo::PrepareStep(Kind::kLight);  // нажатие уходит движку: шаг легкой — до активации клипов
					}
				}
				// ПКМ мыши у кулаков: удар левой движка подменяет LeftAttackAction (флаг — только на время разбора этого события)
				g_rmbMouse = fists && mouse && events && a_event->QUserEvent() == events->leftAttack;
				func(a_this, a_event, a_data);  // раскрутка TSW и движок
				g_rmbMouse = false;
				// ЛКМ: удержание силовую не подает — задержки силовой правой «никогда» (после того, как их выставили движок и DualSpin);
				// у пары и ПКМ (удар левой: тип 1) — тоже, левая силовая по удержанию не нужна
				const auto type = Field<std::int32_t>(a_this, 0x28);
				if (g_settings.lmbNoHold && player && ((type == kRight && EldenInput(player)) || (type == kLeftType && (pair || fists)))) {
					Field<RE::Setting*>(a_this, 0x30) = g_never;
					Field<RE::Setting*>(a_this, 0x38) = g_never;
				}
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

#ifdef TSW_STB_PORT
		void RecordJumpPress(RE::ButtonEvent* a_event)
		{
			if (g_jump.active || g_queuedJump.active || g_landingRoll.active) {
				if (!g_queuedJump.active) {
					g_queuedJump = { true, a_event->GetDevice(), a_event->GetIDCode() };
					g_queuedJump.afterRoll = g_landingRoll.active;
					g_pending = {};
					REX::INFO("буфер прыжка: следующий прыжок ожидает {}", g_queuedJump.afterRoll ? "выхода из уворота" : "cancelJump");
				}
				return;
			}
			if (g_landingReleaseTime > 0.0f) {
				ResetLandingMotion();
			}
			g_jumpExitUntil.store(0);
			g_jumpIntentUntil = Now() + 0.35f;
			g_pending = {};
		}

		// Recognize a jump before the attack handler sees another button from the same input batch.
		// The actual delivery of the jump still belongs to the native JumpHandler.
		struct JumpInputBatch
		{
			static RE::BSEventNotifyControl thunk(RE::PlayerControls* a_controls, RE::InputEvent* const* a_events,
			    RE::BSTEventSource<RE::InputEvent*>* a_source)
			{
				const auto map = RE::ControlMap::GetSingleton();
				const auto events = RE::UserEvents::GetSingleton();
				if (a_events && map && events && map->IsJumpingControlsEnabled() && !a_controls->blockPlayerInput) {
					for (auto input = *a_events; input; input = input->next) {
						const auto button = input->AsButtonEvent();
						if (!button || !button->IsDown()) {
							continue;
						}
						const auto device = button->GetDevice();
						if (device != RE::INPUT_DEVICE::kKeyboard && device != RE::INPUT_DEVICE::kMouse && device != RE::INPUT_DEVICE::kGamepad) {
							continue;
						}
						const auto mapped = map->GetMappedKey(events->jump.c_str(), device);
						if ((button->QUserEvent() == events->jump || (mapped != 0xFF && mapped != 0xFFFFFFFF && mapped == button->GetIDCode())) &&
						    JumpInputEnabled(RE::PlayerCharacter::GetSingleton())) {
							RecordJumpPress(button);
							break;
						}
					}
				}
				return func(a_controls, a_events, a_source);
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

		struct JumpButton
		{
			static void thunk(RE::JumpHandler* a_handler, RE::ButtonEvent* a_event, RE::PlayerControlsData* a_data)
			{
				const auto player = RE::PlayerCharacter::GetSingleton();
				const auto map = RE::ControlMap::GetSingleton();
				if (a_event && g_queuedJump.active && !a_event->IsDown() && JumpInputEnabled(player)) {
					return;
				}
				if (a_event && a_event->IsDown() && JumpInputEnabled(player) && map && map->IsJumpingControlsEnabled()) {
					RecordJumpPress(a_event);
					if (g_queuedJump.active) {
						return;
					}
				}
				func(a_handler, a_event, a_data);
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

		void TryQueuedJump(RE::PlayerCharacter* a_player)
		{
			if (!g_queuedJump.active) {
				return;
			}
			const auto map = RE::ControlMap::GetSingleton();
			if (!JumpInputEnabled(a_player) || !map || !map->IsJumpingControlsEnabled()) {
				ClearQueuedJumpInput();
				return;
			}
			if (g_queuedJump.afterRoll && !g_queuedJump.submitted && !Grounded(a_player)) {
				// Leaving a ledge during a roll is not confirmation of the buffered jump.
				ClearQueuedJumpInput();
				return;
			}
			if (g_jump.active || g_landingRoll.active) {
				return;
			}
			if (JumpAirborne(a_player) && !g_jump.used) {
				// Confirm the next flight before releasing its attack request.
				if (g_queuedJump.afterRoll && g_settings.log) {
					REX::INFO("буфер прыжка: отрыв после уворота, атака в очереди {}", g_queuedAirAttack.active);
				}
				g_queuedJump = {};
				g_jumpIntentUntil = Now() + 0.35f;
				if (g_queuedAirAttack.active) {
					g_queuedAirAttack.sawAir = true;
					g_queuedAirAttack.deadline = Now() + 0.8f;
				}
				return;
			}
			if (!Grounded(a_player)) {
				return;
			}
			const float now = Now();
			if (g_queuedJump.deadline == 0.0f) {
				// Allow the root state to enter locomotion after TSW_JumpAttackEnd.
				g_queuedJump.deadline = now + 0.40f;
				g_queuedJump.nextTry = now + kStep;
			}
			if (now >= g_queuedJump.deadline) {
				REX::INFO("буфер прыжка: следующий прыжок не принят движком");
				ClearQueuedJumpInput();
				return;
			}
			const auto controls = RE::PlayerControls::GetSingleton();
			const auto events = RE::UserEvents::GetSingleton();
			const auto controller = a_player->GetCharController();
			if (now < g_queuedJump.nextTry || !controls || !controls->jumpHandler || !events || controls->blockPlayerInput ||
			    !controls->jumpHandler->IsInputEventHandlingEnabled() ||
			    (controller && !controller->flags.any(RE::CHARACTER_FLAGS::kCanJump))) {
				return;
			}
			// Use the engine event layout as in DualSpin::Send and ShieldBash::SendAttackButton.
			alignas(RE::ButtonEvent) std::byte storage[sizeof(RE::ButtonEvent)]{};
			const auto event = reinterpret_cast<RE::ButtonEvent*>(storage);
			*reinterpret_cast<std::uintptr_t*>(event) = RE::VTABLE_ButtonEvent[0].address();
			event->eventType = RE::INPUT_EVENT_TYPE::kButton;
			event->next = nullptr;
			std::construct_at(&event->userEvent, events->jump);
			event->device = g_queuedJump.device;
			event->idCode = g_queuedJump.key;
			event->value = 1.0f;
			event->heldDownSecs = 0.0f;
			g_queuedJump.nextTry = now + 0.08f;
			if (controls->jumpHandler->CanProcess(event)) {
				g_queuedJump.submitted = true;
				g_jump.used = false;
				g_jumpExitUntil.store(0);
				g_jumpIntentUntil = now + 0.35f;
				JumpButton::func(controls->jumpHandler, event, &controls->data);
				REX::INFO("буфер прыжка: подан штатный ввод прыжка после восстановления");
			}
			std::destroy_at(&event->userEvent);
		}

		bool DefaultRootActive(RE::PlayerCharacter* a_player)
		{
			RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
			if (!a_player->GetAnimationGraphManager(manager) || !manager) {
				return false;
			}
			const RE::BSSpinLockGuard lock(manager->updateLock);
			if (manager->activeGraph >= manager->graphs.size()) {
				return false;
			}
			const auto& graph = manager->graphs[manager->activeGraph];
			const auto root = graph ? graph->behaviorGraph : nullptr;
			if (!root) {
				return false;
			}
			const auto clone = root->rootGeneratorClone.get();
			if (clone && *reinterpret_cast<const std::uintptr_t*>(clone) == RE::VTABLE_hkbStateMachine[0].address()) {
				return static_cast<const RE::hkbStateMachine*>(clone)->currentStateID == kDefaultRootState;
			}
			if (root->activeNodes) {
				for (const auto& info : *root->activeNodes) {
					const auto node = info.nodeClone;
					if (node && *reinterpret_cast<const std::uintptr_t*>(node) == RE::VTABLE_hkbStateMachine[0].address() &&
					    node->name.c_str() && std::string_view(node->name.c_str()) == "RootBehaviorGraph") {
						return static_cast<const RE::hkbStateMachine*>(node)->currentStateID == kDefaultRootState;
					}
				}
			}
			return false;
		}

		void TryQueuedLandingDodge(RE::PlayerCharacter* a_player)
		{
			if (!g_landingDodge.active) {
				return;
			}
			const auto ui = RE::UI::GetSingleton();
			const auto map = RE::ControlMap::GetSingleton();
			if (!Grounded(a_player) || !ui || ui->GameIsPaused() || !map || !map->IsMovementControlsEnabled() ||
			    !map->IsFightingControlsEnabled() || a_player->IsDead() || a_player->IsStaggered() ||
			    a_player->IsOnMount()) {
				ClearLandingDodge(true);
				return;
			}
			if (g_landingDodge.attempted && DodgeInGraph(a_player)) {
				g_landingRoll = { true, true };
				g_dodgeRequestUntil = ::GetTickCount64() + 120;
				ClearLandingDodge();
				REX::INFO("буфер уворота: граф начал уворот после приземления");
				return;
			}
			const float now = Now();
			if (now >= g_landingDodge.deadline) {
				REX::INFO("буфер уворота: граф не принял уворот после приземления");
				ClearLandingDodge(true);
				return;
			}
			if (g_jump.active) {
				if (g_jump.landing) {
					InterruptForDefense(a_player, "уворот после приземления", true);
					g_landingDodge.nextTry = now + kStep;
				}
				return;
			}
			if (now < g_landingDodge.nextTry || !DefaultRootActive(a_player)) {
				return;
			}
			// STB already paid for the dodge and performed its defense checks. Deliver only its
			// animation event once the root has returned to the graph that owns RollStart.
			g_landingDodge.attempted = true;
			g_landingDodge.nextTry = now + 0.10f;
			g_dodgeRequestUntil = ::GetTickCount64() + 150;
			g_wasDodging = true;
			const bool accepted = a_player->NotifyAnimationGraph(g_landingDodge.event);
			REX::INFO("буфер уворота: {} передан в Default_State, принят {}", g_landingDodge.event.c_str(), accepted);
		}
#endif

		// буфер по кадру игрока
		struct PlayerUpdate
		{
			static void thunk(RE::PlayerCharacter* a_this, float a_delta)
			{
#ifdef TSW_STB_PORT
				ObserveDodge(a_this);
				UpdateStbBlockKey(a_this);
				UpdateStbMousePower(a_this);
#endif
				func(a_this, a_delta);
#ifdef TSW_STB_PORT
				if (g_checkDodgeClip.load())
					ObserveDodge(a_this);
#endif
				UpdateJump(a_this, a_delta);
				UpdateDualBlock(a_this);
#ifdef TSW_STB_PORT
				BackhandScabbard::Update(a_this);
				TryStbBash(a_this);
				TryQueuedLandingDodge(a_this);
				if (g_landingRoll.active) {
					const bool stopped = g_landingRoll.stopped;
					g_landingRoll.Advance(a_delta, DodgeInGraph(a_this), ::GetTickCount64() < g_dodgeRequestUntil);
					if (!g_landingRoll.active && g_queuedJump.afterRoll && g_settings.log) {
						REX::INFO("буфер прыжка: выход из уворота, RollStop принят {}", stopped);
					}
				}
				TryQueuedJump(a_this);
				TryQueuedAirAttack(a_this);
#endif
				if (g_pending.active && Now() >= g_pending.nextTry) {
					TryPending(a_this);
				}
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};
	}

#ifdef TSW_STB_PORT
	bool IsDodging(RE::PlayerCharacter* a_player)
	{
		return Dodging(a_player);
	}

	bool DeferBlockSprint(RE::PlayerCharacter* a_player)
	{
		// The sprint decision can run inside PlayerUpdate after a clip was activated.
		// Leave that roll to STB, without consuming the signal for the input handler.
		if (a_player && g_blockSprint.tracking && !g_dualBlock.held && UseAttackMotion() &&
		    (g_checkDodgeClip.load() || !g_settings.jumpAttack) && PlayerDodgeEntry(a_player))
			g_blockSprint.tracking = false;
		return g_blockSprint.Defer(a_player);
	}

	bool JumpLanding()
	{
		return g_jumpLanding.load() && UseAttackMotion();
	}

	// Optional ABI consumed by STB's TUDM input handler. The query has no side effects;
	// preparation is only called after STB has accepted the input and checked its cost.
	extern "C" __declspec(dllexport) bool STBEldenCombatCanDodgeLanding()
	{
		const auto player = RE::PlayerCharacter::GetSingleton();
		return player && g_settings.jumpAttack &&
		       (g_jump.active || (player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone &&
		                         ::GetTickCount64() < g_jumpExitUntil.load())) && Grounded(player);
	}

	extern "C" __declspec(dllexport) bool STBEldenCombatPrepareLandingDodge()
	{
		if (!STBEldenCombatCanDodgeLanding()) {
			return false;
		}
		const auto player = RE::PlayerCharacter::GetSingleton();
		const bool firstContact = g_jump.active && !g_jump.landing;
		if (firstContact) {
			UpdateJump(player, 0.0f);
		}
		const bool needsNativeExit = firstContact && !g_jump.landing;
		ClearLandingDodge(true);
		g_dodgeRequestUntil = ::GetTickCount64() + 120;
		g_wasDodging = true;
		InterruptForDefense(player, "уворот после приземления (ввод STB)", true);
		g_landingRoll = { true };
		if (needsNativeExit) {
			player->NotifyAnimationGraph("JumpLandEnd");
		}
		// STB sends and retries RollStart itself; do not capture its event a second time.
		g_jumpExitUntil.store(0);
		REX::INFO("уворот после приземления: ввод STB принят, передан штатному RollStart");
		return true;
	}

	float InputClock()
	{
		static const auto start = ::GetTickCount64();
		return static_cast<float>(::GetTickCount64() - start) / 1000.0f;
	}

	void ClearTransient()
	{
		if (const auto player = RE::PlayerCharacter::GetSingleton()) {
			player->SetGraphVariableBool(kJumpGraphGuard, false);
			player->SetGraphVariableBool(kPlayerEntry, false);
		}
		g_pending = {};
		g_jump = {};
		g_dualBlock = {};
		g_blockKeyHeld = false;
		g_blockSprint = {};
		g_landingRoll = {};
		ClearQueuedJumpInput();
		ClearLandingDodge(true);
		g_jumpDamage.store({});
		g_jumpLanding.store(false);
		g_jumpExitUntil.store(0);
		ResetLandingMotion();
		ClearLandingRequest();
		g_wasDodging = false;
		g_dodgeOpening = false;
		g_checkDodgeClip.store(false);
		g_spellPress = {};
		g_refreshBindings = true;
		g_dodgeRequestUntil = 0;
		g_stbPowerPressed = false;
		g_rmbHeld = false;
	}
#endif

#ifdef TSW_STB_PORT
	JumpDamage CurrentJumpDamage() { return g_jumpDamage.load(); }
#endif

	bool JumpAttacking()
	{
#ifdef TSW_STB_PORT
		return CurrentJumpDamage().active;
#else
		return g_jump.active;
#endif
	}

	// Состояние кнопки — из опроса DirectInput устройства мыши движка (BSWin32MouseDevice::dInputNextState, обновляется каждый
	// кадр). Событие отпускания до AttackBlockHandler доходит не всегда: после уворота RDF (сам читает ввод) флаг залипал, и
	// силовая без удержания доходила до заряда (заход 2026-11-22 21:50, 7 из 9 лишних зарядов — «атака после уворота»);
	// GetAsyncKeyState под DirectInput игры тоже держал «нажата». Нет устройства — флаг из ProcessButton
	bool HeavyHeld()
	{
#ifdef TSW_STB_PORT
		if (g_spellActive && !g_spellOptions.separate)
			return g_spellPress.heavy && MouseHeld(g_spellAttackButton);
#endif
		const auto manager = RE::BSInputDeviceManager::GetSingleton();
		const auto mouse = manager ? manager->GetMouse() : nullptr;
		if (mouse && !mouse->notInitialized && g_rmbButton >= 0 && g_rmbButton < 8) {
			return (mouse->dInputNextState.rgbButtons[g_rmbButton] & 0x80) != 0;
		}
		return g_rmbHeld;
	}

	void Install()
	{
#ifdef TSW_STB_PORT
		Spellsword::Load();
#endif
		g_settings.rmbPower = ReadFloat("RmbPower", 0.0f) != 0.0f;
		g_settings.lmbNoHold = ReadFloat("LmbNoHold", 0.0f) != 0.0f;
		g_settings.buffer = ReadFloat("Buffer", 0.0f) != 0.0f;
		g_settings.bufferTime = std::clamp(ReadFloat("BufferTime", g_settings.bufferTime), 0.0f, 3.0f);
		g_settings.blockKey = static_cast<int>(ReadFloat("BlockKey", 0.0f));
		g_settings.jumpAttack = ReadFloat("JumpAttack", 0.0f) != 0.0f;
		g_settings.pairAttacks = ReadFloat("PairAttacks", 0.0f) != 0.0f;
		g_settings.log = ReadFloat("Log", 1.0f) != 0.0f;
		REX::INFO("раскладка как в Elden Combat: ПКМ силовая {}, ЛКМ без силовой по удержанию {}, буфер до окна комбо {} ({:.2f} с), блок на "
		          "клавише {:#x} (правая — оружие ближнего боя, левая без оружия и заклинания)",
			g_settings.rmbPower ? "да" : "нет", g_settings.lmbNoHold ? "да" : "нет", g_settings.buffer ? "да" : "нет", g_settings.bufferTime,
			g_settings.blockKey);
		if (g_settings.blockKey > 0 && g_settings.blockKey < 0xFF) {
			// блок с клавиатуры, мышь остается в раскладке: ПКМ отличаем по устройству и забираем под силовую
			Modules::SetBlockKey(g_settings.blockKey, true);
		}
		if (!g_settings.rmbPower && !g_settings.lmbNoHold && !g_settings.buffer && !g_settings.jumpAttack && !g_settings.pairAttacks) {
			return;
		}
		REX::INFO("удар в прыжке: {}", g_settings.jumpAttack ? "включен (оружие с классом EC, 3-е лицо; нужен патч tswjump)" : "выключен");
		if (g_settings.pairAttacks) {
			const REL::Relocation<std::uintptr_t> site{ REL::ID(41361), 0xCB };
			if (*reinterpret_cast<const std::uint8_t*>(site.address()) == 0xE8) {
				LeftAttackAction::func = REL::GetTrampoline().write_call<5>(site.address(), LeftAttackAction::thunk);
#ifndef TSW_STB_PORT
				DualSpin::SetRdfAttackFilter(&RdfAttack);
#endif
				REX::INFO("пара одноручного: ЛКМ — парная серия обоими (у пары разного типа — [Paired] Mixed), ПКМ — силовая правой, клавиша "
				          "блока {:#x} — блок парным; кулаки: ЛКМ — удары правым, ПКМ — парная серия", g_settings.blockKey);
			} else {
				g_settings.pairAttacks = false;
				REX::ERROR("пара одноручного: в HandleLeftAttackEvent+0xCB не вызов — ПКМ остается у движка");
			}
		}
		const auto next = REL::Relocation<RE::Setting*>(REL::ID(509497)).get();
		std::memcpy(g_neverStorage, next, sizeof(RE::Setting));  // копия настоящего Setting (vtable, имя): движок читает только значение
		g_never = reinterpret_cast<RE::Setting*>(g_neverStorage);
		g_never->data.f = kNever;
		ProcessButton::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_AttackBlockHandler[0]).write_vfunc(0x4, ProcessButton::thunk);
		g_settings.blockFilter = g_settings.rmbPower && g_settings.blockKey > 0;
		if (g_settings.blockFilter || g_settings.jumpAttack
#ifdef TSW_STB_PORT
		    || g_settings.buffer
#endif
		) {
			// поверх DodgeCancel и DualSpin (тот же слот 1 подтаблицы IAnimationGraphManagerHolder), они ставятся раньше
			GraphNotify::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_PlayerCharacter[3]).write_vfunc(0x1, GraphNotify::thunk);
		}
		if (g_settings.blockFilter) {
			REX::INFO("раскладка как в Elden Combat: блок только с клавиши {:#x} (blockStart от ПКМ через RDF убирается)", g_settings.blockKey);
		}
		if (g_settings.rmbPower || g_settings.buffer || g_settings.jumpAttack || g_settings.pairAttacks) {
			PlayerUpdate::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_PlayerCharacter[0]).write_vfunc(0xAD, PlayerUpdate::thunk);
		}
#ifdef TSW_STB_PORT
		if (g_settings.jumpAttack) {
			JumpInputBatch::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_PlayerControls[0]).write_vfunc(0x1, JumpInputBatch::thunk);
			JumpButton::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_JumpHandler[0]).write_vfunc(0x4, JumpButton::thunk);
			LandingActivate::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_hkbClipGenerator[0]).write_vfunc(0x4, LandingActivate::thunk);
			LandingVelocityHook<0>::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_bhkCharProxyController[1]).write_vfunc(0x7, LandingVelocityHook<0>::thunk);
			LandingVelocityHook<1>::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_bhkCharRigidBodyController[0]).write_vfunc(0x7, LandingVelocityHook<1>::thunk);
		}
		if (g_settings.rmbPower) {
			if (const auto devices = RE::BSInputDeviceManager::GetSingleton()) {
				devices->AddEventSink(&g_mousePowerInput);
			}
		}
#endif
	}
}
