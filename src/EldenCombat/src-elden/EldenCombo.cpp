#include "EldenCombo.h"

#include "EldenControls.h"

#include <atomic>
#include <map>

#include <Windows.h>
#undef ERROR
#ifdef TSW_STB_PORT
#	include "../src-stb/AttackDamage.h"
#	include "PoseSmoothing.h"
#	include "Spellsword.h"
#	include "STBWeaponSets.h"
#endif

namespace EldenCombo
{
	namespace
	{
#ifdef TSW_STB_PORT
		constexpr auto          kSettingsPath = "Data/SKSE/Plugins/STB_EldenCombat.ini";
#else
		constexpr auto          kSettingsPath = "Data/SKSE/Plugins/TSW_Elden.ini";
#endif
#ifdef TSW_STB_PORT
		constexpr auto          kRules = "STB_EldenCombat.esp";
#else
		constexpr auto          kRules = "TSW_Rules.esp";
#endif
		constexpr RE::FormID    kLightId = 0x915;  // TSW_EldenLight (tools/build_rules.py)
		constexpr RE::FormID    kHeavyId = 0x916;  // TSW_EldenHeavy
		constexpr RE::FormID    kPairedId = 0x917;  // TSW_EldenPaired
		constexpr RE::FormID    kLeftId = 0x918;    // TSW_EldenLeft
		constexpr RE::FormID    kTestId = 0x919;    // TSW_EldenMovesetTest: класс пробы на мече
		constexpr RE::FormID    kArmTestId = 0x91A; // TSW_EldenArmTest: проба поправки рук
		constexpr RE::FormID    kChargeId = 0x91B;  // TSW_EldenCharge: 1 — OAR дает клип заряда силовой
		constexpr int           kMixedPair = 100;   // PairedType пары одноручного разного типа ([Paired] Mixed)
		const RE::BSFixedString kAllowRotation{ "bAllowRotation" };
#ifndef TSW_STB_PORT
		const RE::BSFixedString kIsDodging{ "RDF_IsDodging" };
#endif
		const RE::BSFixedString kBlendCombo{ "blendAttackCombo" };  // длительность входа в атаку и комбо (патч tswblend COMBO_BOUND)
		// события графа: заряд -> быстрая силовая в это состояние силовой (tswblend QUICK_EVENTS), порядок — как kPowerDirs
		constexpr const char* kHeavyQuick[]{ "TSW_HeavyQuickInPlace", "TSW_HeavyQuickFwd", "TSW_HeavyQuickBwd", "TSW_HeavyQuickLft",
			"TSW_HeavyQuickRt" };
		constexpr const char* kPowerDirs[]{ "с места", "вперед", "назад", "влево", "вправо" };

		struct Settings
		{
			bool  combo{ false };
			int   lightSteps{ 4 };
			int   heavySteps{ 2 };
			float resetDelay{ 0.25f };  // с без атаки — комбо с начала
			bool  animDriven{ false };  // легкая атака двигается выпадом клипа
			bool  pinBlend{ false };    // во время атаки каналы Speed/Direction графа — 0 (вариант «с места»)
			float pinTail{ 0.6f };      // с: и после атаки, пока ее клипы смешиваются со стойкой
			bool  charge{ false };      // заряд силовой по удержанию ПКМ ([Combo] Charge)
			bool  blend{ false };       // смешивание старта удара по клипу ([Combo] ClipBlend)
			bool  log{ true };
		} g_settings;

		std::atomic<bool> g_pinBlend{ false };

		constexpr int kKinds = 4;
		RE::TESGlobal* g_steps[kKinds]{};  // по Kind: TSW_EldenLight, TSW_EldenHeavy, TSW_EldenLeft, TSW_EldenPaired
		RE::TESGlobal* g_test{ nullptr };
		constexpr const char* kKindKey[kKinds]{ "Light", "Heavy", "Left", "Paired" };
		constexpr const char* kKindName[kKinds]{ "легкая", "силовая", "левой", "парная" };

		int Index(Kind a_kind)
		{
			return static_cast<int>(a_kind);
		}

		// Классы EC и время прерывания бегом после кадра cancelMove клипа EC (как в EC): TSW_EC_Movesets.ini мода с клипами
#ifdef TSW_STB_PORT
		constexpr auto kClipsPath = "Data/SKSE/Plugins/STB_EldenMovesets.ini";
#else
		constexpr auto kClipsPath = "Data/SKSE/Plugins/TSW_EC_Movesets.ini";
#endif
		constexpr int  kMaxSteps = 9;
		struct Moveset
		{
			int   steps[kKinds]{};
			float move[kKinds][kMaxSteps + 1]{};   // с от взмаха до cancelMove, по шагу (с 1)
			float blend[kKinds][kMaxSteps + 1]{};  // с, смешивание старта удара (TAE Elden Ring), 0 — нет данных
			// заряд силовой по шагу: есть клип, его смешивание и cancelMove, множители урона и равновесия к быстрому удару
			bool  charge[kMaxSteps + 1]{};
			float chargeBlend[kMaxSteps + 1]{};
			float chargeMove[kMaxSteps + 1]{};
			float chargeDamage[kMaxSteps + 1]{};
			float chargeBalance[kMaxSteps + 1]{};
			float chargeFrom[kMaxSteps + 1]{};    // окно заряда, с файла клипа заряда
			float chargeTo[kMaxSteps + 1]{};
			float chargeLength[kMaxSteps + 1]{};  // длина файла клипа заряда: по ней он находится среди активных клипов
		};
		std::map<std::string, Moveset> g_sets;
		std::map<int, std::string>     g_weapons;  // тип оружия (WeaponType) -> класс
		std::map<int, std::string>     g_tests;    // TSW_EldenMovesetTest -> класс пробы на мече
		std::map<int, std::string>     g_paired;   // тип оружия в обеих руках -> класс парных ударов ([Paired])
		// ключевое слово оружия -> класс ([Keywords]: катаны, сабли, рапиры, копья — мод TSW Weapons, TSW_Weapons.esp); важнее типа
		std::vector<std::pair<const RE::BGSKeyword*, std::string>> g_keywords;
#ifdef TSW_STB_PORT
		std::vector<RE::FormID> g_curvedWeapons;
		constexpr char kDamagePath[] = R"(.\Data\SKSE\Plugins\STB_EldenComboDamage.ini)";
		constexpr float kMaxStepDamage = 5.0f;
		float g_pairedDamage{ AttackDamage::kDefaultPairedDamage };
		struct DamageSteps
		{
			std::atomic<float> step[kKinds][kMaxSteps + 1]{};
		};
		std::map<std::string, DamageSteps> g_damageSteps;
		std::atomic<DamageStep> g_attackDamage{};
		std::atomic_uint64_t g_sequence{};
		std::atomic<const std::string*> g_equippedSets[kKinds]{};
		const RE::TESForm* g_equippedRight = nullptr;
		const RE::TESForm* g_equippedLeft = nullptr;
		bool g_equippedValid = false;
		bool g_equippedInitialized = false;

		bool IsCurvedWeapon(const RE::TESForm* a_form)
		{
			return a_form && std::ranges::find(g_curvedWeapons, a_form->GetFormID()) != g_curvedWeapons.end();
		}
#endif
		constexpr int                  kSwordType = 1;
		constexpr int                  kFistType = 0;
		struct MoveCancel
		{
			bool        enabled{ false };
			bool        armed{ false };
			float       at{ 0.0f };
			float       swing{ 0.0f };
			std::string what;
		} g_move;

		std::string ReadClipText(const char* a_section, const char* a_key)
		{
			char buffer[64]{};
			::GetPrivateProfileStringA(a_section, a_key, "", buffer, sizeof(buffer), kClipsPath);
			return buffer;
		}

		float ReadClipFloat(const char* a_section, const char* a_key)
		{
			const auto text = ReadClipText(a_section, a_key);
			try {
				return text.empty() ? 0.0f : std::stof(text);
			} catch (...) {
				return 0.0f;
			}
		}

		// TSW_EC_Movesets.ini (tools/gen_ec_anims.py): [Weapons] тип = класс, [Test] номер = класс, [Paired] Class, у класса шаги и
		// время прерывания бегом
		std::string ReadMovesets()
		{
#ifdef TSW_STB_PORT
			g_curvedWeapons.clear();
			const auto data = RE::TESDataHandler::GetSingleton();
			for (int index = 1; data && index <= 128; ++index) {
				const auto entry = ReadClipText("CurvedWeapons", std::to_string(index).c_str());
				if (entry.empty()) {
					break;
				}
				const auto sep = entry.find('|');
				if (sep == std::string::npos || sep == 0 || sep + 1 == entry.size()) {
					REX::WARN("сабли STB: неверная запись {}", entry);
					continue;
				}
				const char* start = entry.c_str() + sep + 1;
				char* end = nullptr;
				const auto id = std::strtoul(start, &end, 16);
				if (end == start || *end || id == 0 || id > 0xFFFFFF) {
					REX::WARN("сабли STB: неверный FormID {}", entry);
					continue;
				}
				if (const auto weapon = data->LookupForm<RE::TESObjectWEAP>(id, entry.substr(0, sep))) {
					g_curvedWeapons.push_back(weapon->GetFormID());
				} else {
					REX::WARN("сабли STB: оружие {} не найдено", entry);
				}
			}
			REX::INFO("сабли STB: {} форм используют Curvedsword", g_curvedWeapons.size());
#endif
			std::string report;
			for (int type = 0; type <= 10; ++type) {
				const auto name = ReadClipText("Weapons", std::to_string(type).c_str());
				if (!name.empty()) {
					g_weapons[type] = name;
				}
			}
			for (int index = 1; index <= 30; ++index) {
				const auto name = ReadClipText("Test", std::to_string(index).c_str());
				if (!name.empty()) {
					g_tests[index] = name;
				}
			}
			for (int type = 0; type <= 10; ++type) {
				const auto name = ReadClipText("Paired", std::to_string(type).c_str());
				if (!name.empty()) {
					g_paired[type] = name;
				}
			}
			// пара одноручного разного типа: парная серия этого класса (темп — средний двух оружий, его заложил генератор)
			if (const auto mixed = ReadClipText("Paired", "Mixed"); !mixed.empty()) {
				g_paired[kMixedPair] = mixed;
			}
			// [Keywords] EditorID = класс: GetPrivateProfileSectionA отдает «ключ=значение\0…\0\0»
			{
				std::vector<char> buffer(16 * 1024);
				const auto size = ::GetPrivateProfileSectionA("Keywords", buffer.data(), static_cast<DWORD>(buffer.size()), kClipsPath);
				const auto& keywords = RE::TESDataHandler::GetSingleton()->GetFormArray<RE::BGSKeyword>();
				for (const char* entry = buffer.data(); entry < buffer.data() + size && *entry; entry += std::strlen(entry) + 1) {
					const std::string line{ entry };
					const auto        eq = line.find('=');
					if (eq == std::string::npos || line.starts_with(';')) {
						continue;
					}
					const auto key = line.substr(0, eq);
					const auto name = line.substr(eq + 1);
					const RE::BGSKeyword* found = nullptr;
					for (const auto keyword : keywords) {
						if (keyword && _stricmp(keyword->GetFormEditorID(), key.c_str()) == 0) {
							found = keyword;
							break;
						}
					}
					if (!found) {
						REX::INFO("комбо: [Keywords] {} — ключевого слова нет (TSW_Weapons.esp выключен?), класс {} не используется", key, name);
						continue;
					}
					g_keywords.emplace_back(found, name);
				}
			}
			std::vector<std::string> names;
			for (const auto& [type, name] : g_weapons) {
				names.push_back(name);
			}
			for (const auto& [keyword, name] : g_keywords) {
				if (std::ranges::find(names, name) == names.end()) {
					names.push_back(name);
				}
			}
			for (const auto& [index, name] : g_tests) {
				names.push_back(name);
			}
			// класс только парных ударов (у пары разного типа — curvedsword): его шаги серии тоже нужны
			for (const auto& [type, name] : g_paired) {
				if (std::ranges::find(names, name) == names.end()) {
					names.push_back(name);
				}
			}
			for (const auto& name : names) {
				auto& set = g_sets[name];
				std::string line = std::format(" {}:", name);
				for (int k = 0; k < kKinds; ++k) {
					set.steps[k] = std::clamp(static_cast<int>(ReadClipFloat(name.c_str(), kKindKey[k])), 0, kMaxSteps);
					for (int i = 1; i <= set.steps[k]; ++i) {
						set.move[k][i] = ReadClipFloat(name.c_str(), std::format("Move{}{}", kKindKey[k], i).c_str());
						set.blend[k][i] = ReadClipFloat(name.c_str(), std::format("Blend{}{}", kKindKey[k], i).c_str());
					}
					if (set.steps[k] > 0) {
						line += std::format(" {} {}", kKindKey[k], set.steps[k]);
					}
				}
				int charged = 0;
				const int heavy = set.steps[Index(Kind::kHeavy)];
				for (int i = 1; i <= heavy; ++i) {
					set.charge[i] = ReadClipFloat(name.c_str(), std::format("ChargeHeavy{}", i).c_str()) != 0.0f;
					if (!set.charge[i]) {
						continue;
					}
					++charged;
					set.chargeBlend[i] = ReadClipFloat(name.c_str(), std::format("BlendChargeHeavy{}", i).c_str());
					set.chargeMove[i] = ReadClipFloat(name.c_str(), std::format("MoveChargeHeavy{}", i).c_str());
					set.chargeDamage[i] = std::max(1.0f, ReadClipFloat(name.c_str(), std::format("ChargeDamageHeavy{}", i).c_str()));
					set.chargeBalance[i] = std::max(1.0f, ReadClipFloat(name.c_str(), std::format("ChargeBalanceHeavy{}", i).c_str()));
					set.chargeFrom[i] = ReadClipFloat(name.c_str(), std::format("ChargeFromHeavy{}", i).c_str());
					set.chargeTo[i] = ReadClipFloat(name.c_str(), std::format("ChargeToHeavy{}", i).c_str());
					set.chargeLength[i] = ReadClipFloat(name.c_str(), std::format("ChargeLengthHeavy{}", i).c_str());
					if (set.chargeLength[i] <= 0.0f || set.chargeTo[i] <= set.chargeFrom[i]) {
						set.charge[i] = false;  // старый ini без окна заряда
						--charged;
					}
				}
				if (charged > 0) {
					line += std::format(" заряд {}", charged);
				}
				report += line;
			}
			return report;
		}

		struct State
		{
			RE::ATTACK_STATE_ENUM last{ RE::ATTACK_STATE_ENUM::kNone };
			float                 idleSince{ 0.0f };
			bool                  forced{ false };  // bAllowRotation ставили мы
			RE::NiPoint3          forcedFrom{};
			float                 forcedSince{ 0.0f };
		} g_state;

		float Now()
		{
#ifdef TSW_STB_PORT
			return EldenControls::InputClock();
#else
			return static_cast<float>(::GetTickCount64()) / 1000.0f;
#endif
		}

		float ReadFloat(const char* a_key, float a_default)
		{
			char buffer[64]{};
			if (::GetPrivateProfileStringA("Combo", a_key, "", buffer, sizeof(buffer), kSettingsPath) == 0) {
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

		const RE::BGSAttackData* AttackData(RE::PlayerCharacter* a_player)
		{
			const auto process = a_player->currentProcess;
			return process && process->high ? process->high->attackData.get() : nullptr;
		}

		// оружие ближнего боя в правой или кулаки (классы EC есть и у кулаков)
		bool MeleeWeapon(RE::PlayerCharacter* a_player)
		{
			const auto right = a_player->GetEquippedObject(false);
			const auto weapon = right ? right->As<RE::TESObjectWEAP>() : nullptr;
			return (weapon && weapon->IsMelee() && !weapon->IsHandToHandMelee()) || Fists(a_player);
		}

		bool Dodging(RE::PlayerCharacter* a_player)
		{
#ifdef TSW_STB_PORT
			return EldenControls::IsDodging(a_player);
#else
			bool dodging = false;
			return a_player->GetGraphVariableBool(kIsDodging, dodging) && dodging;
#endif
		}

		int Step(const RE::TESGlobal* a_global)
		{
			return a_global ? static_cast<int>(a_global->value + 0.5f) : 1;
		}

		void SetStep(RE::TESGlobal* a_global, int a_step)
		{
			if (a_global) {
				a_global->value = static_cast<float>(a_step);
			}
		}

		std::string Steps()
		{
			return std::format("легкая {}, силовая {}, левой {}, парная {}", Step(g_steps[0]), Step(g_steps[1]), Step(g_steps[2]),
				Step(g_steps[3]));
		}

		void ResetCombo(const char* a_why)
		{
			if (std::ranges::all_of(g_steps, [](const RE::TESGlobal* a_global) { return Step(a_global) == 1; })) {
				return;
			}
			if (g_settings.log) {
				REX::INFO("комбо: сброс ({}) — было {}", a_why, Steps());
			}
			for (auto* global : g_steps) {
				SetStep(global, 1);
			}
		}

		// Класс EC удара этого вида: легкая и силовая — оружие в правой (на мече — проба, если TSW_EldenMovesetTest > 0), удар
		// левой — оружие в левой, парный — [Paired]. Пусто — у оружия класса нет (удары ванильные)
		std::string ClassOf(RE::PlayerCharacter* a_player, Kind a_kind)
		{
			if (a_kind == Kind::kPaired) {
				// пара оружия из модов: ключевое слово класса в обеих руках и у класса есть парная серия (катаны, сабли, рапиры, копья)
				const auto* right = a_player->GetEquippedObject(false);
				const auto* left = a_player->GetEquippedObject(true);
				const auto* rw = right ? right->As<RE::TESObjectWEAP>() : nullptr;
				const auto* lw = left ? left->As<RE::TESObjectWEAP>() : nullptr;
				if (rw && lw) {
#ifdef TSW_STB_PORT
					if (IsCurvedWeapon(rw) && IsCurvedWeapon(lw)) {
						return "curvedsword";
					}
#endif
					for (const auto& [keyword, name] : g_keywords) {
						if (!rw->HasKeyword(keyword)) {
							continue;
						}
#ifdef TSW_STB_PORT
						if (keyword == STBWeaponSets::backhand && STBWeaponSets::Hands(a_player).UseStandardSet())
							break;
#endif
						const bool both = std::ranges::any_of(g_keywords, [&](const auto& a_other) {
							return a_other.second == name && lw->HasKeyword(a_other.first);
						});
						const auto set = g_sets.find(name);
						if (both && set != g_sets.end() && set->second.steps[Index(Kind::kPaired)] > 0) {
							return name;
						}
						break;
					}
				}
				const auto it = g_paired.find(PairedType(a_player));
				return it != g_paired.end() ? it->second : std::string{};
			}
			const auto* object = a_player->GetEquippedObject(a_kind == Kind::kLeft);
			const int   type = Fists(a_player) ? kFistType : WeaponType(object);
#ifdef TSW_STB_PORT
			if (type == kSwordType && IsCurvedWeapon(object)) {
				return "curvedsword";
			}
#endif
			if (const auto* weapon = object ? object->As<RE::TESObjectWEAP>() : nullptr; weapon && type != kFistType) {
				for (const auto& [keyword, name] : g_keywords) {
					if (weapon->HasKeyword(keyword)) {
#ifdef TSW_STB_PORT
						// In a mixed loadout the tanto uses the ordinary dagger's
						// charge windows and damage. Keep the other weapon's own set.
						if (keyword == STBWeaponSets::backhand && STBWeaponSets::Hands(a_player).UseStandardSet())
							break;
						if (name == "katana" && type == 5) {
							return "katana_2h";
						}
						if (name == "spear" && type == 6) {
							return "spear_2h";
						}
#endif
						return name;
					}
				}
			}
			if (type == kSwordType && a_kind != Kind::kLeft && g_test) {
				if (const auto test = g_tests.find(Step(g_test)); Step(g_test) > 0 && test != g_tests.end()) {
					return test->second;
				}
			}
			const auto it = g_weapons.find(type);
			return it != g_weapons.end() ? it->second : std::string{};
		}

		int StepsOf(const std::string& a_class, Kind a_kind)
		{
			const auto it = g_sets.find(a_class);
			const int  steps = it != g_sets.end() ? it->second.steps[Index(a_kind)] : 0;
			if (steps > 0) {
				return steps;
			}
			// класса нет (старый ini или удары ванильные): как раньше, из TSW_Elden.ini
			return a_kind == Kind::kHeavy ? g_settings.heavySteps : a_kind == Kind::kLight ? g_settings.lightSteps : 1;
		}

		// Шаг комбо: глобалка своего вида ставится перед подачей удара (PrepareStep) и не меняется, пока удар идет. Раньше шаг рос на
		// взмахе, и варианты блендера, которые граф включал посреди удара, OAR уже брал из следующего шага (заход 22:33).
		struct Last
		{
			Kind        kind{ Kind::kLight };
			int         step{ 0 };  // 0 — удар без шага (со спринта, щитом, в прыжке) или серии нет
			bool        sprint{ false };
			std::string moveset;
		} g_last;

#ifdef TSW_STB_PORT
		const RE::TESForm* g_lastRight = nullptr;
		const RE::TESForm* g_lastLeft = nullptr;
		bool g_trackedInput = false;

		void UpdateEquippedSets(RE::PlayerCharacter* a_player)
		{
			const auto right = a_player->GetEquippedObject(false);
			const auto left = a_player->GetEquippedObject(true);
			const bool drawn = a_player->GetWeaponState() == RE::WEAPON_STATE::kDrawn;
			if (g_equippedInitialized && g_equippedValid == drawn && right == g_equippedRight && left == g_equippedLeft) {
				return;
			}
			g_equippedInitialized = true;
			g_equippedRight = right;
			g_equippedLeft = left;
			g_equippedValid = drawn;
			for (int k = 0; k < kKinds; ++k) {
				const auto it = g_sets.find(right || left || drawn ? ClassOf(a_player, static_cast<Kind>(k)) : "fist");
				g_equippedSets[k] = it != g_sets.end() && it->second.steps[k] > 0 ? &it->first : nullptr;
			}
		}
#endif

		// Заряд силовой, как в Elden Combat (Combat.cpp: Heavy1Charge, отпускание в окне chargeFrom..chargeTo -> Heavy1 с начала).
		// PrepareStep ставит TSW_EldenCharge = 1, если ПКМ зажата и у шага класса есть клип заряда, — OAR дает Heavy<N>Charge. Окно
		// заряда — по времени активного клипа силовой (ChargeFrom/To/LengthHeavy<N> в TSW_EC_Movesets.ini; события аннотациями граф
		// отбрасывал — имен нет в его событиях): отпустили ПКМ в окне (или раньше — тогда в его начале) — глобалка 0 и событие графа
		// TSW_HeavyQuick (переход патча tswblend в другое состояние силовой, OAR дает быстрый Heavy<N> с начала); держали до конца
		// окна — удар заряжен: множители урона и равновесия шага (ChargeDamageMult / ChargeBalanceMult)
		RE::TESGlobal* g_chargeGlobal{ nullptr };
#ifdef TSW_STB_PORT
		float g_fullChargeScale{ 2.5f / 1.5f };
		PowerDamage g_powerDamage;
#endif
		RE::TESGlobal* g_chargeOff{ nullptr };  // заряд выключен ([Combo] Charge=0): глобалку держим 0 (в сохранении могла остаться 1)
		struct Charge
		{
#ifdef TSW_STB_PORT
			std::atomic<float> fraction{ 0.0f };
			bool released{};
			bool heldInWindow{};
#endif
			std::atomic<bool> full{ false };       // заряжен: множители урона и равновесия
			bool              active{ false };     // идет клип заряда
			bool              found{ false };      // клип заряда найден среди активных (по длине файла)
			int               step{ 0 };
			std::string       moveset;
			float             since{ 0.0f };
			bool              damageLogged{ false };
		} g_charge;

		// что PrepareStep выбрал для удара, который сейчас подают (лог в OnAttackStart)
		struct Prepared
		{
			Kind  kind{ Kind::kLight };
			int   step{ 0 };
			float blend{ 0.0f };
			bool  charge{ false };
#ifdef TSW_STB_PORT
			int previousStep{ 0 };
			int previousCharge{ 0 };
			std::optional<float> previousBlend;
#endif
		} g_prepared;

		bool Chain(RE::PlayerCharacter* a_player)
		{
			const auto state = a_player->GetAttackState();
			if (state != RE::ATTACK_STATE_ENUM::kNone && state < RE::ATTACK_STATE_ENUM::kBash) {
				return true;
			}
#ifdef TSW_STB_PORT
			if (state == RE::ATTACK_STATE_ENUM::kNone && g_state.last != RE::ATTACK_STATE_ENUM::kNone &&
			    g_state.last < RE::ATTACK_STATE_ENUM::kBash) {
				return true;
			}
#endif
			return state == RE::ATTACK_STATE_ENUM::kNone && Now() - g_state.idleSince <= g_settings.resetDelay;
		}

		int NextStep(RE::PlayerCharacter* a_player, Kind a_kind, [[maybe_unused]] float a_pressedAt)
		{
			const auto moveset = ClassOf(a_player, a_kind);
			const int steps = StepsOf(moveset, a_kind);
#ifdef TSW_STB_PORT
			if (moveset != g_last.moveset || a_player->GetEquippedObject(false) != g_lastRight ||
			    a_player->GetEquippedObject(true) != g_lastLeft) {
				return 1;
			}
#endif
			// как в EC: после легкой со спринта (RunLight) — Light2, после парного со спринта (PairedRun) — Paired2, после силовой
			// со спринта — с начала
			const bool runStart = g_last.sprint && g_last.kind == a_kind && (a_kind == Kind::kLight || a_kind == Kind::kPaired);
			const int  last = runStart ? 1 : g_last.step;
			const bool chain = Chain(a_player)
#ifdef TSW_STB_PORT
			                   || (a_pressedAt >= 0.0f && a_pressedAt <= g_state.idleSince + g_settings.resetDelay)
#endif
				;
			return chain && last > 0 && g_last.kind == a_kind ? last % steps + 1 : 1;
		}

		bool BothPaired(RE::PlayerCharacter* a_player)
		{
			return PairedType(a_player) >= 0;
		}

		// вид удара по событию данных атаки: attackStartLeftHand / …SprintLeftHand — левой (у двух мечей — парный со спринта),
		// attackStartDualWield — парный, силовые — силовая; раскрутка (attackPowerStartDualWield) — не серия
		Kind KindOf(RE::PlayerCharacter* a_player, std::string_view a_event, bool a_power, bool a_sprint)
		{
			if (a_event.find("DualWield") != std::string_view::npos) {
				return a_power ? Kind::kHeavy : Kind::kPaired;
			}
			if (a_event.find("LeftHand") != std::string_view::npos) {
				return a_sprint && !a_power && BothPaired(a_player) ? Kind::kPaired : Kind::kLeft;
			}
			if (a_event.find("H2HLeft") != std::string_view::npos) {
				return Kind::kLeft;  // левый кулак (AttackStartH2HLeft)
			}
			return a_power ? Kind::kHeavy : Kind::kLight;
		}

		// удар начался (kDraw): запомнить вид и шаг, которые выбрал OAR
		void OnAttackStart(RE::PlayerCharacter* a_player)
		{
			using Flag = RE::AttackData::AttackFlag;
			const auto  data = AttackData(a_player);
			const char* event = data && data->event.c_str() ? data->event.c_str() : "?";
			const bool  power = data && data->data.flags.any(Flag::kPowerAttack);
			const bool  bash = data && data->data.flags.any(Flag::kBashAttack);
			const bool  sprint = std::string_view{ event }.find("Sprint") != std::string_view::npos;
			const bool  spin = power && std::string_view{ event }.find("DualWield") != std::string_view::npos;
			const Kind  kind = KindOf(a_player, event, power, sprint);
			g_move.armed = false;  // прерывание бегом — свое у каждого удара, с его взмаха
#ifdef TSW_STB_PORT
			g_lastRight = a_player->GetEquippedObject(false);
			g_lastLeft = a_player->GetEquippedObject(true);
			++g_sequence;
			g_attackDamage.store({});
#endif
			if (EldenControls::JumpAttacking()) {
				g_last = { kind, 0, false, {} };  // удар в прыжке — не шаг серии
				if (g_settings.log) {
					REX::INFO("комбо: удар в прыжке — {}, серия не считается", power ? "силовой" : "легкий");
				}
				return;
			}
			const bool counted = !bash && !sprint && !spin;
			g_last = { kind, counted ? Step(g_steps[Index(kind)]) : 0, sprint && !bash, ClassOf(a_player, kind) };
#ifdef TSW_STB_PORT
			const auto it = g_damageSteps.find(g_last.moveset);
			if (data && !bash && !spin && it != g_damageSteps.end()) {
				const auto& set = g_sets.at(it->first);
				const auto i = g_last.step;
				if (sprint || (i > 0 && i <= set.steps[Index(kind)])) {
					// Один множитель на всё нажатие, общий для обеих рук и оружейной магии.
					const auto scale = AttackDamage::ComboStep(it->second.step[Index(kind)][i].load(),
					    kind == Kind::kPaired, sprint, g_pairedDamage);
					const auto hold = kind == Kind::kHeavy && !sprint ? set.chargeTo[i] - set.chargeFrom[i] : 0.0f;
					g_attackDamage.store({ data, &it->first, scale, hold, i, kind, i == set.steps[Index(kind)], sprint, g_sequence.load() });
				}
			}
#endif
			// заряд: этот удар — клип заряда, если PrepareStep поставил TSW_EldenCharge = 1 (OAR уже выбрал клип)
			g_charge.full = false;
#ifdef TSW_STB_PORT
			g_charge.fraction = 0.0f;
#endif
			g_charge.found = false;
#ifdef TSW_STB_PORT
			g_charge.released = false;
			g_charge.heldInWindow = false;
#endif
			g_charge.damageLogged = false;
			g_charge.active = g_chargeGlobal && kind == Kind::kHeavy && counted && Step(g_chargeGlobal) == 1;
			g_charge.step = g_last.step;
			g_charge.moveset = g_last.moveset;
			g_charge.since = Now();
			if (g_settings.log && (g_settings.charge || g_settings.blend) && counted && g_prepared.kind == kind && g_prepared.step == g_last.step) {
				REX::INFO("комбо: {} шаг {} — {}смешивание {:.2f} с", kKindName[Index(kind)], g_last.step,
					kind != Kind::kHeavy || !g_settings.charge ? "" : g_charge.active ? "заряд (ПКМ зажата), " : "без заряда, ",
					g_prepared.blend);
			}
			if (g_settings.log) {
				// проба поправки рук (TSW_EldenArmTest, gen_ec_anims.py ARM_VARIANTS): значение глобалки на этом ударе
				static const auto armTest = [] {
					const auto data = RE::TESDataHandler::GetSingleton();
					return data ? data->LookupForm<RE::TESGlobal>(kArmTestId, kRules) : nullptr;
				}();
				REX::INFO("комбо: удар {} — {}{}{} (класс {}{})", event, bash ? "щитом" : spin ? "раскрутка" : sprint ? "со спринта, " : "",
					bash || spin ? "" : kKindName[Index(kind)], counted ? std::format(" шаг {}", g_last.step) : "",
					g_last.moveset.empty() ? "нет" : g_last.moveset,
					armTest && armTest->value != 0.0f ? std::format(", TSW_EldenArmTest {}", Step(armTest)) : "");
			}
		}

		// взмах: окно прерывания бегом для этого удара
		void OnSwing()
		{
			g_move.armed = false;
			if (!g_move.enabled || g_last.step <= 0 || g_last.step > kMaxSteps) {
				return;
			}
			const auto  it = g_sets.find(g_last.moveset);
			const bool  full = g_charge.full.load() && g_last.kind == Kind::kHeavy;
			const float delay = it == g_sets.end() ? 0.0f : full ? it->second.chargeMove[g_last.step] : it->second.move[Index(g_last.kind)][g_last.step];
			if (delay > 0.0f) {
				g_move = { true, true, Now() + delay, Now(), std::format("{} {} {}", g_last.moveset, kKindKey[Index(g_last.kind)], g_last.step) };
			}
		}

		// легкая атака ближнего боя, которую ведет наш bAllowRotation (силовую и со спринта ведет граф)
		bool LightMelee(RE::PlayerCharacter* a_player, RE::ATTACK_STATE_ENUM a_state)
		{
			using State = RE::ATTACK_STATE_ENUM;
			using Flag = RE::AttackData::AttackFlag;
			if (a_state == State::kNone || a_state >= State::kBash || !MeleeWeapon(a_player) || Dodging(a_player) ||
				EldenControls::JumpAttacking()) {
				return false;
			}
			const auto data = AttackData(a_player);
			if (!data || data->data.flags.any(Flag::kPowerAttack) || data->data.flags.any(Flag::kBashAttack)) {
				return false;
			}
			const auto event = data->event.c_str();
			return !event || std::string_view{ event }.find("Sprint") == std::string_view::npos;
		}

		void UpdateMotion(RE::PlayerCharacter* a_player, RE::ATTACK_STATE_ENUM a_state, bool a_useMotion)
		{
			// При смене камеры пройти штатное освобождение только нашего bAllowRotation.
			const bool want = a_useMotion && LightMelee(a_player, a_state);
			if (want) {
				bool current = false;
				if (!a_player->GetGraphVariableBool(kAllowRotation, current) || !current) {
					a_player->SetGraphVariableBool(kAllowRotation, true);
				}
				if (!g_state.forced) {
					g_state.forced = true;
					g_state.forcedFrom = a_player->GetPosition();
					g_state.forcedSince = Now();
				}
				return;
			}
			if (!g_state.forced) {
				return;
			}
			g_state.forced = false;
			// перешли в силовую — переменную держит ее модификатор, не трогаем; иначе возвращаем движение от управления
			const auto data = AttackData(a_player);
			const bool power = a_state != RE::ATTACK_STATE_ENUM::kNone && data && data->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack);
			if (!power) {
				a_player->SetGraphVariableBool(kAllowRotation, false);
			}
			if (g_settings.log) {
				const auto  moved = a_player->GetPosition() - g_state.forcedFrom;
				const float yaw = a_player->GetAngleZ();
				const float forward = moved.x * std::sin(yaw) + moved.y * std::cos(yaw);
				REX::INFO("шаг легкой атаки: движение от анимации {:.2f} с, сдвиг {:.0f} (вперед {:.0f}){}", Now() - g_state.forcedSince,
					moved.Length(), forward, power ? ", дальше силовая" : "");
			}
		}

		// после кадра cancelMove WASD прерывает удар: attackStop графу и AttackStopHandler (41733), как уворот в DodgeCancel
		void UpdateMoveCancel(RE::PlayerCharacter* a_player, RE::ATTACK_STATE_ENUM a_state)
		{
			if (!g_move.armed) {
				return;
			}
			// замах (kDraw) — уже следующий удар серии: таймер прошлого удара его не прерывает (заход 2026-11-21 02:47: силовую шаг 1
			// оборвал таймер Heavy 2 через 0,55 с после начала)
			if (a_state == RE::ATTACK_STATE_ENUM::kNone || a_state == RE::ATTACK_STATE_ENUM::kDraw || a_state >= RE::ATTACK_STATE_ENUM::kBash) {
				g_move.armed = false;
				return;
			}
			if (Now() < g_move.at) {
				return;
			}
			const auto controls = RE::PlayerControls::GetSingleton();
			if (!controls || controls->data.moveInputVec.Length() < 0.3f || Dodging(a_player)) {
				return;
			}
			g_move.armed = false;
			a_player->NotifyAnimationGraph("attackStop");
			using AttackStopHandle_t = bool (*)(void*, RE::Actor*);
			static const REL::Relocation<AttackStopHandle_t> attackStopHandle{ REL::ID(41733) };
			attackStopHandle(nullptr, a_player);
			if (g_settings.log) {
				REX::INFO("комбо: {} прерван бегом через {:.2f} с после взмаха (cancelMove с {:.2f} с)", g_move.what, Now() - g_move.swing,
					g_move.at - g_move.swing);
			}
		}

		// ---- Трасса атаки игрока (диагностика, [Combo] Trace): события графа и смена клипов от начала атаки до 0,3 с после конца.
		// По длине файла клипа видно, какой клип EC подставил OAR (Light1 2,77 с, Light2 3,10 с …), по localTime — откуда он играет.
		struct ClipInfo
		{
			float duration{ 0.0f };
			float localTime{ 0.0f };
			float playbackSpeed{ 1.0f };
		};

		struct Trace
		{
			std::atomic<bool>               active{ false };
			std::atomic<std::uint64_t>      since{ 0 };
			float                           endAt{ 0.0f };
			RE::ATTACK_STATE_ENUM           state{ RE::ATTACK_STATE_ENUM::kNone };
			std::map<std::string, ClipInfo> clips;
		} g_trace;

		// Датчики дрожи (2026-11-24: «персонаж дрожит при парных атаках сабель, как будто на переходе между ударами»). Два вида:
		// скачок скорости персонажа за кадр (движение корня: AMR по animmotion, при смене клипа в том же узле графа) и рывок
		// поворота головы за кадр (поза: вторая разность мирового поворота, в пересчете на 60 к/с). Строка в лог — со списком
		// клипов и их временем; в конце трассы — сводка.
		struct Shake
		{
			bool         havePos{ false }, haveVel{ false };
			RE::NiPoint3 pos{}, vel{};
			RE::NiMatrix3 head[2]{};
			int          nHead{ 0 };
			float        avgDv{ 0.0f }, avgHead{ 0.0f };
			int          jumps{ 0 }, jerks{ 0 }, lines{ 0 };
			float        maxDv{ 0.0f }, maxHead{ 0.0f };
		} g_shake;
		constexpr float kShakeDv = 150.0f;   // ед/с за кадр: скачок скорости
		constexpr float kShakeHead = 5.0f;   // °/кадр² (60 к/с): рывок головы
		constexpr int   kShakeLines = 120;

		float RotAngle(const RE::NiMatrix3& a)
		{
			const float tr = a.entry[0][0] + a.entry[1][1] + a.entry[2][2];
			return std::acos(std::clamp((tr - 1.0f) * 0.5f, -1.0f, 1.0f)) * 57.29578f;
		}

		std::string ClipList(const std::map<std::string, ClipInfo>& a_clips)
		{
			std::string out;
			for (const auto& [name, info] : a_clips) {
				out += std::format("{}{} {:.2f}", out.empty() ? "" : ", ", name, info.localTime);
			}
			return out;
		}

		void UpdateShake(RE::PlayerCharacter* a_player, float a_dt, float a_t, const std::map<std::string, ClipInfo>& a_clips)
		{
			auto& s = g_shake;
			if (a_dt < 0.002f || a_dt > 0.1f) {
				return;
			}
			const auto pos = a_player->GetPosition();
			if (s.havePos) {
				const auto vel = (pos - s.pos) / a_dt;
				if (s.haveVel) {
					const float dv = (vel - s.vel).Length();
					s.maxDv = std::max(s.maxDv, dv);
					if (dv > kShakeDv && dv > 3.0f * s.avgDv) {
						++s.jumps;
						if (s.lines++ < kShakeLines) {
							const float yaw = a_player->GetAngleZ();
							const auto  fwd = [&](const RE::NiPoint3& v) { return v.x * std::sin(yaw) + v.y * std::cos(yaw); };
							REX::INFO("трасса атаки {:.3f}: дрожь — скачок скорости {:.0f} ед/с (вперед {:.0f} -> {:.0f}, всего {:.0f} -> {:.0f}), "
									  "кадр {:.1f} мс | {}", a_t, dv, fwd(s.vel), fwd(vel), s.vel.Length(), vel.Length(), a_dt * 1000.0f, ClipList(a_clips));
						}
					}
					s.avgDv = s.avgDv * 0.9f + std::min(dv, kShakeDv) * 0.1f;
				}
				s.vel = vel;
				s.haveVel = true;
			}
			s.pos = pos;
			s.havePos = true;
			const auto root = a_player->Get3D(false);
			const auto node = root ? root->GetObjectByName(RE::BSFixedString("NPC Head [Head]")) : nullptr;
			if (!node) {
				return;
			}
			const auto& r = node->world.rotate;
			if (s.nHead >= 2) {
				const auto d1 = s.head[0].Transpose() * s.head[1];
				const auto d2 = s.head[1].Transpose() * r;
				const float k = (1.0f / 60.0f) / a_dt;
				const float jerk = RotAngle(d1.Transpose() * d2) * k * k;
				s.maxHead = std::max(s.maxHead, jerk);
				if (jerk > kShakeHead && jerk > 3.0f * s.avgHead) {
					++s.jerks;
					if (s.lines++ < kShakeLines) {
						REX::INFO("трасса атаки {:.3f}: дрожь — рывок головы {:.1f}°/кадр² (скорость {:.1f} -> {:.1f}°/кадр), кадр {:.1f} мс | {}", a_t,
							jerk, RotAngle(d1) * k, RotAngle(d2) * k, a_dt * 1000.0f, ClipList(a_clips));
					}
				}
				s.avgHead = s.avgHead * 0.9f + std::min(jerk, kShakeHead) * 0.1f;
			}
			s.head[0] = s.nHead >= 1 ? s.head[1] : r;
			s.head[1] = r;
			s.nHead = std::min(s.nHead + 1, 2);
		}

		float TraceTime()
		{
			return (::GetTickCount64() - g_trace.since.load()) / 1000.0f;
		}

		std::map<std::string, ClipInfo> ActiveClips(RE::PlayerCharacter* a_player)
		{
			std::map<std::string, ClipInfo> out;
			RE::BSTSmartPointer<RE::BSAnimationGraphManager> manager;
			if (!a_player->GetAnimationGraphManager(manager) || !manager || manager->activeGraph >= manager->graphs.size()) {
				return out;
			}
			const auto& graph = manager->graphs[manager->activeGraph];
			const auto  root = graph ? graph->behaviorGraph : nullptr;
			if (!root || !root->activeNodes) {
				return out;
			}
			for (const auto& info : *root->activeNodes) {
				const auto node = info.nodeClone;
				if (!node || *reinterpret_cast<const std::uintptr_t*>(node) != RE::VTABLE_hkbClipGenerator[0].address()) {
					continue;
				}
				const auto  clip = static_cast<const RE::hkbClipGenerator*>(node);
				const auto  control = clip->animationControl.get();
				const auto  binding = control ? control->binding : nullptr;
				const auto  animation = binding ? binding->animation.get() : nullptr;
				std::string key = clip->name.c_str() ? clip->name.c_str() : "?";
				out[key] = { animation ? animation->duration : 0.0f, clip->localTime, clip->playbackSpeed };
			}
			return out;
		}

		struct GraphSink : RE::BSTEventSink<RE::BSAnimationGraphEvent>
		{
			RE::BSEventNotifyControl ProcessEvent(const RE::BSAnimationGraphEvent* a_event, RE::BSTEventSource<RE::BSAnimationGraphEvent>*) override
			{
				if (!a_event || !a_event->tag.c_str()) {
					return RE::BSEventNotifyControl::kContinue;
				}
				if (!g_trace.active.load()) {
					return RE::BSEventNotifyControl::kContinue;
				}
				const std::string_view tag{ a_event->tag.c_str() };
				if (tag.starts_with("Sound") || tag.starts_with("Foot") || tag.starts_with("TDM") || tag == "animmotion") {
					return RE::BSEventNotifyControl::kContinue;
				}
				const auto payload = a_event->payload.c_str();
				REX::INFO("трасса атаки {:.3f}: событие {}{}{}", TraceTime(), tag, payload && *payload ? "." : "", payload ? payload : "");
				return RE::BSEventNotifyControl::kContinue;
			}
		} g_graphSink;

		bool g_traceOn{ false };

		void UpdateTrace(RE::PlayerCharacter* a_player, RE::ATTACK_STATE_ENUM a_state, float a_dt)
		{
			using State = RE::ATTACK_STATE_ENUM;
			if (!g_trace.active.load()) {
				if (a_state == State::kNone || a_state >= State::kBash || !MeleeWeapon(a_player)) {
					return;
				}
				a_player->AddAnimationGraphEventSink(&g_graphSink);  // повтор не добавляет второй раз; граф пересоздается при загрузке
				g_trace.since = ::GetTickCount64();
				g_trace.clips.clear();
				g_trace.state = State::kNone;
				g_trace.endAt = 0.0f;
				g_trace.active = true;
				g_shake = {};
				const auto data = AttackData(a_player);
				REX::INFO("трасса атаки: начало, {}, шаги: {}", data && data->event.c_str() ? data->event.c_str() : "?", Steps());
			}
			const float t = TraceTime();
			if (a_state != g_trace.state) {
				REX::INFO("трасса атаки {:.3f}: состояние {} -> {}", t, static_cast<int>(g_trace.state), static_cast<int>(a_state));
				g_trace.state = a_state;
			}
			const auto clips = ActiveClips(a_player);
			for (const auto& [name, info] : clips) {
				const auto old = g_trace.clips.find(name);
				if (old == g_trace.clips.end()) {
					REX::INFO("трасса атаки {:.3f}: клип + {} (файл {:.2f} с, с {:.3f}, темп ×{:.3f})",
						t, name, info.duration, info.localTime, info.playbackSpeed);
				} else if (std::abs(old->second.duration - info.duration) > 0.001f || info.localTime + 0.05f < old->second.localTime) {
					REX::INFO("трасса атаки {:.3f}: клип ~ {} (файл {:.2f} -> {:.2f} с, время {:.3f} -> {:.3f}, темп ×{:.3f})",
						t, name, old->second.duration, info.duration, old->second.localTime, info.localTime, info.playbackSpeed);
				}
			}
			for (const auto& [name, info] : g_trace.clips) {
				if (!clips.contains(name)) {
					REX::INFO("трасса атаки {:.3f}: клип - {} (на {:.3f})", t, name, info.localTime);
				}
			}
			g_trace.clips = clips;
			UpdateShake(a_player, a_dt, t, clips);
			if (a_state == State::kNone) {
				if (g_trace.endAt == 0.0f) {
					g_trace.endAt = t + 0.3f;
				} else if (t >= g_trace.endAt) {
					REX::INFO("трасса атаки {:.3f}: конец; дрожь — скачков скорости {} (наибольший {:.0f} ед/с), рывков головы {} (наибольший "
							  "{:.1f}°/кадр²)", t, g_shake.jumps, g_shake.maxDv, g_shake.jerks, g_shake.maxHead);
					g_trace.active = false;
				}
			} else {
				g_trace.endAt = 0.0f;
				if (t > 6.0f) {
					REX::INFO("трасса атаки {:.3f}: обрезана (6 с)", t);
					g_trace.active = false;
				}
			}
		}

		// Каналы Speed/Direction — 0, пока идет атака и пока ее клипы еще смешиваются со стойкой (attackStop -> бег/стойка 0,2 с):
		// иначе граф в смешивании включал варианты «шагом/бегом/назад» с их ванильным движением, и возврат в стойку дергался
		// (трасса 2026-11-20 23:02). Хвост — до PinTail секунд, пока в графе есть клип с «Attack» в имени
		float g_pinTailUntil{ 0.0f };
		bool  g_pinWasMelee{ false };

		bool AttackClipActive(RE::PlayerCharacter* a_player)
		{
			for (const auto& [name, info] : ActiveClips(a_player)) {
#ifdef TSW_STB_PORT
				// Корневые состояния прыжка не переиспользуют клипы наземной серии.
				if (name.starts_with("TSW_JumpAttack") || name.starts_with("STB_JumpAttackLand")) {
					continue;
				}
#endif
				if (name.find("Attack") != std::string::npos) {
					return true;
				}
			}
			return false;
		}

		void UpdatePin(RE::PlayerCharacter* a_player, bool a_melee, bool a_useMotion)
		{
			if (!g_settings.pinBlend) {
				return;
			}
			if (!a_useMotion || Dodging(a_player)
#ifdef TSW_STB_PORT
			    || EldenControls::JumpAttacking()
#endif
			) {
				g_pinBlend = false;
				g_pinTailUntil = 0.0f;
				g_pinWasMelee = false;
				return;
			}
			if (a_melee) {
				g_pinBlend = true;
				g_pinWasMelee = true;
				return;
			}
			if (g_pinWasMelee) {
				g_pinWasMelee = false;
				g_pinTailUntil = Now() + g_settings.pinTail;
			}
			g_pinBlend = Now() < g_pinTailUntil && AttackClipActive(a_player);
			if (!g_pinBlend) {
				g_pinTailUntil = 0.0f;
			}
		}

		// ПКМ силовой зажата: опрос DirectInput мыши движка (EldenControls::HeavyHeld)
		bool HeavyHeld()
		{
			return EldenControls::HeavyHeld();
		}

		const Moveset* SetOf(const std::string& a_class)
		{
			const auto it = g_sets.find(a_class);
			return it != g_sets.end() ? &it->second : nullptr;
		}

		void StopCharge()
		{
			g_charge.active = false;
			if (g_chargeGlobal && Step(g_chargeGlobal) != 0) {
				SetStep(g_chargeGlobal, 0);
			}
		}

		// Состояния силовой (1HM_AttackBehavior: с места, вперед, назад, влево, вправо), чьи клипы сейчас в графе (играют или гаснут):
		// бит по kPowerDirs. По имени клип-генератора: <хват>_AttackPower (с места), …Fwd…, …Bwd…, …Left…, …Right…; со спринта — не в счет
		unsigned PowerStatesActive(RE::PlayerCharacter* a_player)
		{
			unsigned mask = 0;
			for (const auto& [name, info] : ActiveClips(a_player)) {
				if (name.find("AttackPower") == std::string::npos || name.find("Sprint") != std::string::npos) {
					continue;
				}
				const int dir = name.find("Fwd") != std::string::npos   ? 1 :
				                name.find("Bwd") != std::string::npos   ? 2 :
				                name.find("Left") != std::string::npos  ? 3 :
				                name.find("Right") != std::string::npos ? 4 :
				                                                          0;
				mask |= 1u << dir;
			}
			return mask;
		}

		// Отпустили ПКМ в окне заряда: быстрая силовая того же шага с начала (как EC Start(Heavy<N>)). Состояние — первое из пяти,
		// чей клип сейчас не в графе: переход в еще гаснущее Havok делает эхом (клип перематывается, файл остается от прошлого шага;
		// с replaceOnEcho OAR файл менял, но события старого оставались — два взмаха и два попадания, заход 2026-11-22 23:22)
		void ReleaseCharge(RE::PlayerCharacter* a_player)
		{
			StopCharge();
			const auto set = SetOf(g_charge.moveset);
			const int  step = g_charge.step;
			const float blend = set && step > 0 && step <= kMaxSteps ? set->blend[Index(Kind::kHeavy)][step] : 0.0f;
			if (g_settings.blend && blend > 0.0f) {
				a_player->SetGraphVariableFloat(kBlendCombo, blend);
			}
			const unsigned active = PowerStatesActive(a_player);
			int            dir = -1;
			for (int d = 0; d < 5; ++d) {
				if ((active & (1u << d)) == 0) {
					dir = d;
					break;
				}
			}
			if (dir < 0) {
#ifdef TSW_STB_PORT
				g_charge.fraction = 0.0f;
#endif
				REX::WARN("заряд: все пять состояний силовой в графе — быстрая не подана, удар остается заряжаемым клипом без бонуса");
				return;
			}
			const bool accepted = a_player->NotifyAnimationGraph(kHeavyQuick[dir]);
			if (!accepted) {
#ifdef TSW_STB_PORT
				g_charge.fraction = 0.0f;
#endif
				REX::ERROR("заряд: граф не принял {} (нет патча tswblend с зарядом?) — удар остается заряжаемым клипом без бонуса", kHeavyQuick[dir]);
			} else if (g_settings.log) {
				REX::INFO("заряд: ПКМ отпущена через {:.2f} с — быстрая силовая {} шаг {} в состояние «{}» (в графе {:05b}, смешивание {:.2f} с)",
					Now() - g_charge.since, g_charge.moveset, step, kPowerDirs[dir], active, blend);
			}
		}

		void UpdateCharge(RE::PlayerCharacter* a_player, RE::ATTACK_STATE_ENUM a_state)
		{
			if (!g_charge.active) {
				if (a_state == RE::ATTACK_STATE_ENUM::kNone) {
					g_charge.full = false;
#ifdef TSW_STB_PORT
					g_charge.fraction = 0.0f;
#endif
					StopCharge();
				}
				return;
			}
			if (a_state == RE::ATTACK_STATE_ENUM::kNone || Dodging(a_player)) {
				g_charge.full = false;
#ifdef TSW_STB_PORT
				g_charge.fraction = 0.0f;
#endif
				StopCharge();
				return;
			}
			const auto set = SetOf(g_charge.moveset);
			const int  i = std::clamp(g_charge.step, 0, kMaxSteps);
			if (!set || !set->charge[i]) {
				StopCharge();
				return;
			}
#ifdef TSW_STB_PORT
			// Release belongs to this attack even before OAR exposes its clip.
			if (!HeavyHeld())
				EndHeavyPress();
#endif
			// клип заряда среди активных: силовая, длина файла как у Heavy<N>Charge; время — самое позднее (их может быть два в
			// смешивании входа)
			float time = -1.0f;
			for (const auto& [name, info] : ActiveClips(a_player)) {
				if (name.find("AttackPower") != std::string::npos && std::abs(info.duration - set->chargeLength[i]) < 0.02f) {
					time = std::max(time, info.localTime);
				}
			}
			if (time < 0.0f) {
				// не нашли — OAR не дал клип заряда (глобалка не успела?) или длина не та; ждем до 0,5 с, потом бросаем
				if (!g_charge.found && Now() - g_charge.since > 0.5f) {
					REX::WARN("заряд: клип заряда {} шаг {} (длина {:.2f} с) не найден среди клипов графа — заряд снят", g_charge.moveset,
						g_charge.step, set->chargeLength[i]);
					StopCharge();
				}
				return;
			}
			g_charge.found = true;
#ifdef TSW_STB_PORT
			if (!g_charge.released && time >= set->chargeFrom[i])
				g_charge.heldInWindow = true;
			// Publish the live fraction for the bound-weapon preview. A release
			// uses this same sample, then StopCharge freezes it until the hit.
			const float span = set->chargeTo[i] - set->chargeFrom[i];
			g_charge.fraction = g_charge.heldInWindow && span > 0.0f ?
			    std::clamp((time - set->chargeFrom[i]) / span, 0.0f, 1.0f) : 0.0f;
			// An early tap can first become visible after the whole window (late clip
			// load). Do not replay an attack that has already reached its strike.
			if (time >= set->chargeTo[i] && g_charge.released && !g_charge.heldInWindow) {
				StopCharge();
				return;
			}
#endif
			if (time >= set->chargeTo[i]) {
				g_charge.full = true;
#ifdef TSW_STB_PORT
				g_charge.fraction = 1.0f;
#endif
				StopCharge();
				if (g_settings.log) {
#ifdef TSW_STB_PORT
					REX::INFO("заряд: силовая {} шаг {} заряжена (клип {:.2f} с, {:.2f} с от начала), равновесие ×{:.2f}",
						g_charge.moveset, g_charge.step, time, Now() - g_charge.since, set->chargeBalance[i]);
#else
					REX::INFO("заряд: силовая {} шаг {} заряжена (клип {:.2f} с, {:.2f} с от начала), урон ×{:.2f}, равновесие ×{:.2f}",
						g_charge.moveset, g_charge.step, time, Now() - g_charge.since, set->chargeDamage[i], set->chargeBalance[i]);
#endif
				}
				return;
			}
			// ПКМ отпущена: в окне — сразу быстрая, раньше окна — в его начале (как EC)
#ifdef TSW_STB_PORT
			if (time >= set->chargeFrom[i] && g_charge.released) {
				if (g_settings.log && !g_charge.heldInWindow)
					REX::INFO("заряд STB: короткое нажатие, шаг {} без заряда", g_charge.step);
#else
			if (time >= set->chargeFrom[i] && !HeavyHeld()) {
#endif
				ReleaseCharge(a_player);
			}
		}

		void Update(RE::PlayerCharacter* a_player, float a_delta)
		{
			using State = RE::ATTACK_STATE_ENUM;
			const auto state = a_player->GetAttackState();
#ifdef TSW_STB_PORT
			UpdateEquippedSets(a_player);
			if (state == State::kNone) {
				g_attackDamage.store({});
			}
#endif
			if (g_traceOn) {
				UpdateTrace(a_player, state, a_delta);
			}
			if (g_settings.charge) {
				UpdateCharge(a_player, state);
			}
			const bool melee = state != State::kNone && state < State::kBash && MeleeWeapon(a_player);
			const bool useMotion = EldenControls::UseAttackMotion();
			UpdatePin(a_player, melee, useMotion);
			if (useMotion) {
				UpdateMoveCancel(a_player, state);
			} else {
				g_move.armed = false;
			}
			if (g_settings.animDriven) {
				UpdateMotion(a_player, state, useMotion);
			}
			if (!g_settings.combo) {
				g_state.last = state;
				return;
			}
			if (state == State::kDraw && g_state.last != State::kDraw && melee
#ifdef TSW_STB_PORT
			    && !g_trackedInput
#endif
			) {
				OnAttackStart(a_player);
			}
#ifdef TSW_STB_PORT
			g_trackedInput = false;
#endif
			if (useMotion && state == State::kSwing && g_state.last != State::kSwing && melee) {
				OnSwing();
			}
			if (state == State::kNone) {
				if (g_state.last != State::kNone) {
					g_state.idleSince = Now();
				} else if (Now() - g_state.idleSince > g_settings.resetDelay) {
					ResetCombo("нет атаки");  // удар без PrepareStep (из уворота и т. п.) начнет с первого
				}
			}
			if (a_player->GetWeaponState() != RE::WEAPON_STATE::kDrawn) {
				ResetCombo("оружие убрано");
			}
			// Блок обрывает серию полностью: следующий удар — первый шаг (пользователь 2026-11-23: «после блока может следующая атака
			// в комбо прокнуть» — NextStep продолжал серию по g_last). Ждущий в буфере удар сбрасывает EldenControls
			if (a_player->IsBlocking() && (g_last.step != 0 || !g_last.moveset.empty())) {
				if (g_settings.log) {
					REX::INFO("комбо: блок — серия с начала (было {} шаг {})", kKindName[Index(g_last.kind)], g_last.step);
				}
				g_last = {};
				ResetCombo("блок");
			}
			g_state.last = state;
		}

		// Каналы графа Speed и Direction (HitFrame_RE.md STB): легкая — блендер по Direction из блендеров по SpeedDamped, и
		// выпад сам разгонял Speed — граф включал варианты «на ходу/бегом/назад» (своя смесь клипов и движения). Во время атаки
		// ближнего боя игрока выход каналов — 0: один вариант «с места». События движения канал шлет по настоящей скорости.
		struct SpeedPoll
		{
#ifdef TSW_STB_PORT
			static void thunk
#else
			static std::int64_t thunk
#endif
				(std::uintptr_t a_this, bool a_events)
			{
#ifdef TSW_STB_PORT
				func(a_this, a_events);
#else
				const auto result = func(a_this, a_events);
#endif
				if (g_pinBlend.load(std::memory_order_relaxed) && EldenControls::UseAttackMotion() &&
					*reinterpret_cast<RE::Actor**>(a_this + 0x28) == RE::PlayerCharacter::GetSingleton()) {
					*reinterpret_cast<float*>(a_this + 0x18) = 0.0f;
				}
#ifndef TSW_STB_PORT
				return result;
#endif
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};
		struct DirectionPoll
		{
#ifdef TSW_STB_PORT
			static void thunk
#else
			static std::int64_t thunk
#endif
				(std::uintptr_t a_this, bool a_events)
			{
#ifdef TSW_STB_PORT
				func(a_this, a_events);
#else
				const auto result = func(a_this, a_events);
#endif
				if (g_pinBlend.load(std::memory_order_relaxed) && EldenControls::UseAttackMotion() &&
					*reinterpret_cast<RE::Actor**>(a_this + 0x28) == RE::PlayerCharacter::GetSingleton()) {
					*reinterpret_cast<float*>(a_this + 0x18) = 0.0f;
				}
#ifndef TSW_STB_PORT
				return result;
#endif
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};

		// слот 1 vtable канала = PollChannelUpdateImpl, иначе не ставим
		template <class T>
		bool HookChannel(REL::ID a_vtable, REL::ID a_poll, const char* a_name)
		{
			REL::Relocation<std::uintptr_t> vtable{ a_vtable };
			const auto slot = reinterpret_cast<const std::uintptr_t*>(vtable.address())[1];
			bool compatible = slot == a_poll.address();
#ifdef TSW_STB_PORT
			HMODULE owner = nullptr;
			const auto stb = ::GetModuleHandleW(L"STB.dll");
			// STB меняет те же виртуальные функции, со штатными аргументами канала.
			if (!compatible && stb &&
			    ::GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
			        reinterpret_cast<LPCWSTR>(slot), &owner) && owner == stb) {
				compatible = true;
				REX::INFO("комбо: канал {} — вызов STB перед правкой значения", a_name);
			}
#endif
			if (!compatible) {
				REX::ERROR("комбо: канал {} — слот 1 vtable {:#x} не PollChannelUpdateImpl {:#x}, не ставлю", a_name, slot, a_poll.address());
				return false;
			}
			T::func = vtable.write_vfunc(1, T::thunk);
			return true;
		}

		struct PlayerUpdate
		{
			static void thunk(RE::PlayerCharacter* a_this, float a_delta)
			{
#ifdef TSW_STB_PORT
				PoseSmoothing::Frame(a_this, a_delta);
#endif
				func(a_this, a_delta);
				Update(a_this, a_delta);
			}
			static inline REL::Relocation<decltype(thunk)> func;
		};
	}

#ifdef TSW_STB_PORT
	void PreparePoseSync()
	{
		PoseSmoothing::Prepare(ReadFloat("InertializationMs", 0.f));
	}
#endif

	void Install()
	{
		g_settings.combo = ReadFloat("Combo", 0.0f) != 0.0f;
		g_settings.lightSteps = std::clamp(static_cast<int>(ReadFloat("LightSteps", 4.0f)), 1, 9);
		g_settings.heavySteps = std::clamp(static_cast<int>(ReadFloat("HeavySteps", 2.0f)), 1, 9);
		g_settings.resetDelay = std::clamp(ReadFloat("ResetDelay", g_settings.resetDelay), 0.0f, 5.0f);
		g_settings.animDriven = ReadFloat("LightAnimDriven", 0.0f) != 0.0f;
		g_settings.log = ReadFloat("Log", 1.0f) != 0.0f;
		g_move.enabled = ReadFloat("MoveCancel", 0.0f) != 0.0f;
		g_traceOn = ReadFloat("Trace", 0.0f) != 0.0f;
		g_settings.pinBlend = ReadFloat("PinBlend", 0.0f) != 0.0f;
		g_settings.pinTail = std::clamp(ReadFloat("PinTail", g_settings.pinTail), 0.0f, 2.0f);
		g_settings.charge = ReadFloat("Charge", 0.0f) != 0.0f;
#ifdef TSW_STB_PORT
		g_fullChargeScale = std::clamp(ReadFloat("FullChargeScale", 2.5f / 1.5f), 1.0f, 5.0f);
		const float pairedDamage = ReadFloat("PairedDamage", AttackDamage::kDefaultPairedDamage);
		if (std::isfinite(pairedDamage))
			g_pairedDamage = std::clamp(pairedDamage, 0.0f, kMaxStepDamage);
		REX::INFO("комбо STB: урон обычных парных серий ×{:.2f}", g_pairedDamage);
		g_powerDamage.sprint = ReadFloat("SprintPowerDamage", g_powerDamage.sprint);
		g_powerDamage.jump = ReadFloat("JumpPowerDamage", g_powerDamage.jump);
		g_powerDamage.ground = ReadFloat("GroundPowerDamage", g_powerDamage.ground);
		g_powerDamage.fullCharge = ReadFloat("ChargedPowerDamage", g_powerDamage.fullCharge);
		REX::INFO("множители силовых STB: прыжок ×{:.2f}, спринт ×{:.2f}, наземная ×{:.2f} до ×{:.2f}",
		    g_powerDamage.jump, g_powerDamage.sprint, g_powerDamage.ground, g_powerDamage.fullCharge);
#endif
		g_settings.blend = ReadFloat("ClipBlend", 0.0f) != 0.0f;
		if (g_settings.pinBlend) {
			const bool speed = HookChannel<SpeedPoll>(REL::ID(260606), REL::ID(37382), "Speed");
			const bool direction = HookChannel<DirectionPoll>(REL::ID(260610), REL::ID(37377), "Direction");
			g_settings.pinBlend = speed || direction;
			REX::INFO("комбо: во время атаки каналы графа Speed {} / Direction {} = 0 (вариант удара «с места»)", speed ? "да" : "нет",
				direction ? "да" : "нет");
		}
		const auto movesets = ReadMovesets();
		REX::INFO("комбо: классы EC ({}):{}{}{}", kClipsPath, movesets.empty() ? " нет файла или классов — шаги из TSW_Elden.ini" : movesets,
			[] {
				std::string text;
				for (const auto& [type, name] : g_paired) {
					text += std::format("{}{}={}", text.empty() ? "; парные (тип=класс) " : ", ", type, name);
				}
				return text;
			}(),
			[] {
				std::string text;
				for (const auto& [keyword, name] : g_keywords) {
					text += std::format("{}{}={}", text.empty() ? "; по ключевому слову " : ", ", keyword->GetFormEditorID(), name);
				}
				return text;
			}());
		if (g_move.enabled) {
			g_move.enabled = !g_sets.empty();
			REX::INFO("комбо: бег прерывает удар после cancelMove — {}", g_move.enabled ? "время у каждого шага класса" : "нет классов, выключено");
		}
		if (!g_settings.combo && !g_settings.animDriven) {
			REX::INFO("комбо и шаг легкой атаки: выключено (нет TSW_Elden.ini или [Combo] Combo=0 и LightAnimDriven=0)");
			return;
		}
		const auto data = RE::TESDataHandler::GetSingleton();
		g_test = data ? data->LookupForm<RE::TESGlobal>(kTestId, kRules) : nullptr;
		if (g_settings.combo) {
			constexpr RE::FormID ids[kKinds]{ kLightId, kHeavyId, kLeftId, kPairedId };
			for (int k = 0; k < kKinds; ++k) {
				g_steps[k] = data ? data->LookupForm<RE::TESGlobal>(ids[k], kRules) : nullptr;
			}
			if (std::ranges::any_of(g_steps, [](const RE::TESGlobal* a_global) { return !a_global; })) {
				REX::ERROR("комбо: нет глобалок TSW_EldenLight/Heavy/Left/Paired в {} (старый ESP?) — комбо выключено", kRules);
				g_settings.combo = false;
			} else {
				for (auto* global : g_steps) {
					SetStep(global, 1);
				}
			}
		}
		if (g_settings.charge) {
			g_chargeGlobal = data ? data->LookupForm<RE::TESGlobal>(kChargeId, kRules) : nullptr;
			const bool any = std::ranges::any_of(g_sets, [](const auto& a_set) { return std::ranges::any_of(a_set.second.charge, std::identity{}); });
			if (!g_chargeGlobal || !g_settings.combo || !any) {
				REX::ERROR("заряд силовой: {} — выключен", !g_chargeGlobal ? std::format("нет глобалки TSW_EldenCharge {:#x} в {} (старый ESP?)", kChargeId, kRules) :
				                                         !g_settings.combo ? "комбо выключено" : "в TSW_EC_Movesets.ini нет ChargeHeavy* (старый мод с клипами?)");
				g_settings.charge = false;
				g_chargeGlobal = nullptr;
			} else {
				SetStep(g_chargeGlobal, 0);
			}
		}
		if (!g_settings.charge) {
			g_chargeOff = data ? data->LookupForm<RE::TESGlobal>(kChargeId, kRules) : nullptr;
		}
		REX::INFO("комбо: заряд силовой по удержанию ПКМ — {}; смешивание старта удара по клипу (blendAttackCombo) — {}",
			g_settings.charge ? "да" : "нет", g_settings.blend ? "да" : "нет");
#ifdef TSW_STB_PORT
		PoseSmoothing::Activate(g_traceOn);
#endif
		PlayerUpdate::func = REL::Relocation<std::uintptr_t>(RE::VTABLE_PlayerCharacter[0]).write_vfunc(0xAD, PlayerUpdate::thunk);
		REX::INFO("комбо: {} (без класса легких {}, силовых {}; сброс через {:.2f} с без атаки); шаг легкой атаки от анимации: {}; проба "
		          "классов на мече: {}",
			g_settings.combo ? "включено" : "выключено", g_settings.lightSteps, g_settings.heavySteps, g_settings.resetDelay,
			g_settings.animDriven ? "да" : "нет", g_test ? std::format("TSW_EldenMovesetTest ({} классов)", g_tests.size()) : "нет глобалки");
		if (g_traceOn) {
			REX::INFO("трасса атаки: включена — события графа и клипы игрока на каждую атаку ([Combo] Trace=0 — выключить)");
		}
	}

	void PrepareStep(Kind a_kind, float a_pressedAt)
	{
		const auto player = RE::PlayerCharacter::GetSingleton();
		if (!g_settings.combo || !player) {
			return;
		}
		const int step = NextStep(player, a_kind, a_pressedAt);
		auto*     global = g_steps[Index(a_kind)];
#ifdef TSW_STB_PORT
		const int previousStep = Step(global);
		const int previousCharge = Step(g_chargeGlobal);
#endif
		if (Step(global) != step) {
			SetStep(global, step);
		}
		if (g_chargeOff && Step(g_chargeOff) != 0) {
			SetStep(g_chargeOff, 0);
		}
		if (!g_settings.charge && !g_settings.blend) {
#ifdef TSW_STB_PORT
			g_prepared = { a_kind, step, 0.0f, false, previousStep, previousCharge, std::nullopt };
#endif
			return;
		}
		const auto set = SetOf(ClassOf(player, a_kind));
		const int  i = std::clamp(step, 0, kMaxSteps);
		// заряд: ПКМ зажата, у шага класса есть клип заряда, удар не со спринта (со спринта — RunHeavy)
		const bool sprintStart = player->IsSprinting() && player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone;
		const bool charge = g_settings.charge && a_kind == Kind::kHeavy && set && set->charge[i] && !sprintStart && HeavyHeld();
		if (g_chargeGlobal && Step(g_chargeGlobal) != (charge ? 1 : 0)) {
			SetStep(g_chargeGlobal, charge ? 1 : 0);
		}
		const float blend = !set ? 0.0f : charge ? set->chargeBlend[i] : set->blend[Index(a_kind)][i];
#ifdef TSW_STB_PORT
		std::optional<float> previousBlend;
#endif
		if (g_settings.blend && blend > 0.0f) {
#ifdef TSW_STB_PORT
			float value = 0.0f;
			if (player->GetGraphVariableFloat(kBlendCombo, value)) {
				previousBlend = value;
			}
#endif
			player->SetGraphVariableFloat(kBlendCombo, blend);
		}
#ifdef TSW_STB_PORT
		g_prepared = { a_kind, step, blend, charge, previousStep, previousCharge, previousBlend };
#else
		g_prepared = { a_kind, step, blend, charge };
#endif
	}

#ifdef TSW_STB_PORT
	const PowerDamage& PowerDamageTargets()
	{
		return g_powerDamage;
	}

	float ChargeFraction(RE::Actor* a_attacker)
	{
		return g_settings.charge && a_attacker && a_attacker->IsPlayerRef() && !EldenControls::JumpAttacking() ?
		    g_charge.fraction.load() : 0.0f;
	}
#endif

	float ChargeDamageMult(RE::Actor* a_attacker)
	{
#ifdef TSW_STB_PORT
		// Сохраняем расчет STB, включая его нормировку, перки и броню.
		const float fraction = ChargeFraction(a_attacker);
		const float result = std::lerp(1.0f, g_fullChargeScale, fraction);
		if (fraction > 0.0f && g_settings.log && !g_charge.damageLogged) {
			g_charge.damageLogged = true;
			REX::INFO("заряд STB: заполнение {:.0f}%, коэффициент поверх урона STB ×{:.3f}", fraction * 100.0f, result);
		}
		return result;
#else
		if (!g_settings.charge || !a_attacker || !a_attacker->IsPlayerRef() || !g_charge.full.load()) {
			return 1.0f;
		}
		const auto set = SetOf(g_charge.moveset);
		const float mult = set ? set->chargeDamage[std::clamp(g_charge.step, 0, kMaxSteps)] : 1.0f;
		if (g_settings.log && !g_charge.damageLogged) {
			g_charge.damageLogged = true;
			REX::INFO("заряд: удар заряженной силовой — урон ×{:.2f}", mult);
		}
		return mult;
#endif
	}

	float ChargeBalanceMult(RE::Actor* a_attacker)
	{
		if (!g_settings.charge || !a_attacker || !a_attacker->IsPlayerRef() || !g_charge.full.load()) {
			return 1.0f;
		}
		const auto set = SetOf(g_charge.moveset);
		return set ? set->chargeBalance[std::clamp(g_charge.step, 0, kMaxSteps)] : 1.0f;
	}

#ifdef TSW_STB_PORT
	bool TraceEnabled() { return g_traceOn; }

	const std::string* AttackMoveset(Kind a_kind)
	{
		// Before the first contact the speed channels can run on a graph worker.
		// Read immutable moveset names already published by the player update.
		const auto step = g_attackDamage.load();
		return step.kind == a_kind && step.moveset ? step.moveset : g_equippedSets[Index(a_kind)].load();
	}

	DamageStep CurrentDamageStep(RE::PlayerCharacter* a_player, const RE::BGSAttackData* a_attack)
	{
		if (!a_player || !a_attack || !g_settings.combo || a_attack->data.flags.any(RE::AttackData::AttackFlag::kBashAttack))
			return {};
		const auto damage = g_attackDamage.load();
		const std::string_view event = a_attack->event.c_str() ? a_attack->event.c_str() : "";
		const bool sprint = event.find("Sprint") != std::string_view::npos;
		// Прыжок и спринт не продвигают серию. У спринта EC заменяет текущую ATKD своей копией.
		const bool jump = EldenControls::JumpAttacking();
		if (sprint || jump) {
			const bool power = a_attack->data.flags.any(RE::AttackData::AttackFlag::kPowerAttack);
			// A paired sprint normally starts on the left. The engine can also
			// pass the right sprint record for a contact from the same attack.
			const bool pairedRun = sprint && !jump && !power &&
			    AttackSpeed::LightSprint(AttackSpeed::SourceEvent(event)) && BothPaired(a_player);
			const auto kind = pairedRun ? Kind::kPaired : KindOf(a_player, event, power, sprint);
			const auto found = g_damageSteps.find(ClassOf(a_player, kind));
			if (found != g_damageSteps.end()) {
				float first = 0.f;
				if (sprint && !power && !jump) {
					const bool paired = kind == Kind::kPaired;
					const auto weight = found->second.step[Index(paired ? Kind::kPaired : Kind::kLight)][1].load();
					first = AttackDamage::ComboStep(weight, paired, false, g_pairedDamage);
				}
				DamageStep result{ a_attack, &found->first, 1.0f, 0.0f, 0, kind, false, sprint, g_sequence.load(), first };
				if (sprint && power && !jump) {
					const auto& heavy = found->second.step[Index(Kind::kHeavy)];
					result.heavyWeights[0] = heavy[1].load();
					result.heavyWeights[1] = heavy[2].load();
				}
				return result;
			}
			return {};
		}
		// Precision может передать другую ATKD для левого клинка, включая силовые двумя руками.
		if (damage.attack == a_attack || (damage.attack && damage.attack == AttackData(a_player) &&
			(damage.kind == Kind::kPaired || PairedType(a_player) >= 0 || Fists(a_player))))
			return damage;
		return {};
	}

	void EndHeavyPress()
	{
		if (g_charge.active)
			g_charge.released = true;
	}

	void TrackAcceptedAttack(RE::PlayerCharacter* a_player)
	{
		if (g_settings.combo) {
			OnAttackStart(a_player);
			g_trackedInput = true;
		}
	}

	void RestoreRejectedAttack(RE::PlayerCharacter* a_player)
	{
		if (!g_settings.combo || g_prepared.step <= 0) {
			return;
		}
		SetStep(g_steps[Index(g_prepared.kind)], g_prepared.previousStep);
		SetStep(g_chargeGlobal, g_prepared.previousCharge);
		if (g_prepared.previousBlend) {
			a_player->SetGraphVariableFloat(kBlendCombo, *g_prepared.previousBlend);
		}
		g_prepared = {};
	}

	void ClearTransient()
	{
		PoseSmoothing::Reset();
		Interrupt("смена сохранения");
		g_pinBlend = false;
		g_pinTailUntil = 0.0f;
		g_pinWasMelee = false;
		g_state = {};
		g_trackedInput = false;
		g_equippedInitialized = false;
	}

	void Interrupt(const char* a_reason)
	{
		if (g_settings.log && (g_last.step != 0 || g_last.sprint)) {
			REX::INFO("комбо STB: {} — сброшен {} шаг {}", a_reason, kKindName[Index(g_last.kind)], g_last.step);
		}
		g_last = {};
		g_lastRight = nullptr;
		g_lastLeft = nullptr;
		++g_sequence;
		g_attackDamage.store({});
		g_prepared = {};
		g_move.armed = false;
		g_charge.full = false;
		g_charge.fraction = 0.0f;
		StopCharge();
		ResetCombo(a_reason);
	}

	namespace
	{
		struct MenuVector
		{
			float x;
			float y;
		};

		using MenuRender = void(__stdcall*)();
		struct DamageMenu
		{
			bool (*combo)(const char*, const char*, int);
			void (*endCombo)();
			bool (*select)(const char*, bool, int, MenuVector);
			bool (*button)(const char*, MenuVector);
			bool (*input)(const char*, float*, float, float, const char*, int);
			void (*text)(const char*, const char*);
		} g_damageMenu;

		void __stdcall RenderSpellswordMenu()
		{
			using namespace Spellsword;
			auto opt = requested.load();
			const auto busyKeys = occupied.load();
			static bool failed = false;
			const auto save = [&](const char* a_name, int a_value) {
				failed = !::WritePrivateProfileStringA("Spellsword", a_name, std::to_string(a_value).c_str(), path);
				if (!failed)
					requested.store(opt);
			};
			auto& menu = g_damageMenu;
			menu.text("Третье лицо · оружие справа, заклинание слева", nullptr);
			constexpr const char* modes[]{ "Стандартная", "Отдельная клавиша заклинания" };
			if (menu.combo("Раскладка", modes[opt.separate], 0)) {
				for (std::uint16_t i = 0; i < 2; ++i) {
					if (menu.select(modes[i], opt.separate == i, 0, {})) {
						opt.separate = i;
						save("SeparateKey", i);
					}
				}
				menu.endCombo();
			}
			if (opt.separate) {
				const int index = Spellsword::Index(opt.key);
				if (menu.combo("Заклинание", keys[index].name, 0)) {
					for (int i = 0; i < static_cast<int>(std::size(keys)); ++i) {
						if (!(busyKeys & (1u << i)) && menu.select(keys[i].name, index == i, 0, {})) {
							opt.key = keys[i].code;
							save("SpellKey", opt.key);
						}
					}
					menu.endCombo();
				}
				if (conflict.load() || (busyKeys & (1u << Spellsword::Index(opt.key))))
					menu.text("Клавиша занята. До замены действует стандартная раскладка.", nullptr);
				else
					menu.text("ЛКМ — лёгкая атака. ПКМ — силовая, удержание заряжает удар.", nullptr);
				menu.text("В списке скрыты клавиши, занятые в управлении игры.", nullptr);
			} else {
				const auto label = std::format("{} мс", opt.delay);
				if (menu.combo("Удержание ЛКМ", label.c_str(), 0)) {
					for (int delay : delays) {
						if (menu.select(std::format("{} мс", delay).c_str(), opt.delay == delay, 0, {})) {
							opt.delay = static_cast<std::uint16_t>(delay);
							save("HoldMs", delay);
						}
					}
					menu.endCombo();
				}
				menu.text("ЛКМ — лёгкая при отпускании, удержание — силовая.", nullptr);
				menu.text("ПКМ — заклинание. Для заряда силовой продолжайте держать ЛКМ.", nullptr);
			}
			menu.text("Клавиша блока остаётся прежней. Отпустите кнопки для смены раскладки.", nullptr);
			if (failed)
				menu.text("Не удалось сохранить STB_EldenSpellsword.ini.", nullptr);
		}

		constexpr const char* kSeriesLabel[]{ "Обычные", "Силовые", "Левой рукой", "Парные" };
		const std::map<std::string_view, const char*> kClassLabels{
			{ "battleaxe", "Секира" }, { "colossalsword", "Гигантский меч" }, { "curvedsword", "Сабля" },
			{ "dagger", "Кинжал" }, { "fist", "Кулаки" }, { "greatsword", "Двуручный меч" },
			{ "erdlc_lightgreatsword1h", "Длинный меч" }, { "erdlc_backhandblade", "Танто (обратный хват)" },
			{ "katana", "Катана" }, { "katana_2h", "Двуручная катана" }, { "mace", "Булава" },
			{ "spear", "Копьё" }, { "spear_2h", "Двуручное копьё / посох" }, { "sword", "Меч" }, { "thrustingsword", "Рапира" },
			{ "waraxe", "Топор" }, { "warhammer", "Молот" },
		};

		const char* ClassLabel(const std::string& a_name)
		{
			const auto entry = kClassLabels.find(a_name);
			return entry == kClassLabels.end() ? a_name.c_str() : entry->second;
		}

		void __stdcall RenderDamageMenu()
		{
			static auto selected = g_damageSteps.begin();
			static int kind = 0;
			if (g_damageMenu.button("Выбрать набор оружия в руках", {})) {
				const auto paired = g_equippedSets[Index(Kind::kPaired)].load();
				if (paired && kind == Index(Kind::kLight)) {
					kind = Index(Kind::kPaired);
				}
				const auto name = g_equippedSets[kind].load();
				if (name) {
					selected = g_damageSteps.find(*name);
				} else {
					for (int k = 0; k < kKinds; ++k) {
						if (const auto fallback = g_equippedSets[k].load()) {
							selected = g_damageSteps.find(*fallback);
							kind = k;
							break;
						}
					}
				}
			}
			if (g_damageMenu.combo("Набор анимаций", ClassLabel(selected->first), 0)) {
				for (auto it = g_damageSteps.begin(); it != g_damageSteps.end(); ++it) {
					if (g_damageMenu.select(ClassLabel(it->first), it == selected, 0, {})) {
						selected = it;
					}
				}
				g_damageMenu.endCombo();
			}
			auto& [name, damage] = *selected;
			const auto& set = g_sets.at(name);
			if (set.steps[kind] <= 0) {
				kind = static_cast<int>(std::ranges::find_if(set.steps, [](int a_steps) { return a_steps > 0; }) - set.steps);
			}
			if (g_damageMenu.combo("Серия", kSeriesLabel[kind], 0)) {
				for (int k = 0; k < kKinds; ++k) {
					if (set.steps[k] > 0 && g_damageMenu.select(kSeriesLabel[k], k == kind, 0, {})) {
						kind = k;
					}
				}
				g_damageMenu.endCombo();
			}
			if (g_damageMenu.text) {
				g_damageMenu.text("Множитель шага. Для нескольких попаданий учитываются их число и темп атаки.", nullptr);
				if (kind == Index(Kind::kPaired))
					g_damageMenu.text(std::format("Дополнительный множитель парной серии ×{:.2f}", g_pairedDamage).c_str(), nullptr);
			}
			for (int i = 1; i <= set.steps[kind]; ++i) {
				auto& setting = damage.step[kind][i];
				float value = setting.load();
				const auto key = std::format("{}{}", kKindKey[kind], i);
				const auto label = std::format("Удар {} ({})##{}{}", i, key, name, key);
				if (g_damageMenu.input(label.c_str(), &value, 0.05f, 0.25f, "%.2f", 0) && std::isfinite(value)) {
					value = std::clamp(std::round(value * 100.0f) / 100.0f, 0.0f, kMaxStepDamage);
					const auto settings = std::format("{:.2f}", value);
					if (::WritePrivateProfileStringA(name.c_str(), key.c_str(), settings.c_str(), kDamagePath)) {
						setting.store(value);
					} else {
						REX::ERROR("комбо STB: не удалось записать множитель {}/{}", name, key);
					}
				}
			}
		}
	}

	void InstallDamageMenu()
	{
		for (const auto& [name, set] : g_sets) {
			if (!g_settings.combo)
				break;
			if (std::ranges::none_of(set.steps, [](int a_steps) { return a_steps > 0; })) {
				continue;
			}
			auto& damage = g_damageSteps.try_emplace(name).first->second;
			for (int k = 0; k < kKinds; ++k) {
				for (int i = 1; i <= set.steps[k]; ++i) {
					char valueText[32]{};
					const auto key = std::format("{}{}", kKindKey[k], i);
					const float fallback = 1.0f + 0.05f * static_cast<float>(i - 1);
					::GetPrivateProfileStringA(name.c_str(), key.c_str(), "", valueText, static_cast<DWORD>(std::size(valueText)), kDamagePath);
					char* end = nullptr;
					const float value = std::strtof(valueText, &end);
					damage.step[k][i].store(end != valueText && *end == '\0' && std::isfinite(value) ?
						std::clamp(value, 0.0f, kMaxStepDamage) : fallback);
				}
			}
		}
		const auto dll = ::GetModuleHandleW(L"SKSEMenuFramework.dll");
		if (!dll) {
			return;
		}
		const auto lookup = [dll]<class T>(T& a_target, const char* a_export) {
			a_target = reinterpret_cast<T>(::GetProcAddress(dll, a_export));
			return a_target != nullptr;
		};
		void (*addItem)(const char*, MenuRender) = nullptr;
		if (lookup(addItem, "AddSectionItem") && lookup(g_damageMenu.combo, "igBeginCombo") &&
		    lookup(g_damageMenu.endCombo, "igEndCombo") && lookup(g_damageMenu.select, "igSelectable_Bool") &&
		    lookup(g_damageMenu.button, "igButton") &&
		    lookup(g_damageMenu.input, "igInputFloat")) {
			if (!g_damageSteps.empty())
				addItem("STB Elden Combat/Урон серий", RenderDamageMenu);
			if (lookup(g_damageMenu.text, "igTextUnformatted"))
				addItem("STB Elden Combat/Спеллсворд", RenderSpellswordMenu);
		} else {
			REX::WARN("комбо STB: входные точки SKSE Menu Framework недоступны");
		}
	}

	bool SprintAttackClipActive(RE::PlayerCharacter* a_player)
	{
		const auto clips = ActiveClips(a_player);
		return std::ranges::any_of(clips, [](const auto& entry) {
			const auto& name = entry.first;
			return name.find("Sprint") != std::string::npos && name.find("Attack") != std::string::npos;
		});
	}
#endif

	bool PowerClipFading(RE::PlayerCharacter* a_player)
	{
		return a_player && g_settings.combo && a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone && PowerStatesActive(a_player) != 0;
	}

	bool AttackClipFading(RE::PlayerCharacter* a_player)
	{
		return a_player && g_settings.combo && a_player->GetAttackState() == RE::ATTACK_STATE_ENUM::kNone && AttackClipActive(a_player);
	}

	int WeaponType(const RE::TESForm* a_form)
	{
		const auto weapon = a_form ? a_form->As<RE::TESObjectWEAP>() : nullptr;
		if (!weapon) {
			return -1;
		}
		using Type = RE::WEAPON_TYPE;
		switch (weapon->GetWeaponType()) {
		case Type::kHandToHandMelee:
			return 0;
		case Type::kOneHandSword:
			return 1;
		case Type::kOneHandDagger:
			return 2;
		case Type::kOneHandAxe:
			return 3;
		case Type::kOneHandMace:
			return 4;
		case Type::kTwoHandSword:
			return 5;
		case Type::kTwoHandAxe:
			// секира и молот у движка один тип; OAR различает по ключевому слову WeapTypeWarhammer
			return weapon->HasKeywordString("WeapTypeWarhammer") ? 10 : 6;
		case Type::kBow:
			return 7;
		case Type::kStaff:
			return 8;
		case Type::kCrossbow:
			return 9;
		default:
			return -1;
		}
	}

	bool HasMoveset(int a_type)
	{
		return g_weapons.contains(a_type);
	}

	int PairedType(RE::PlayerCharacter* a_player)
	{
		if (!a_player) {
			return -1;
		}
		const int right = WeaponType(a_player->GetEquippedObject(false));
		const int left = WeaponType(a_player->GetEquippedObject(true));
		if (right > 0 && right == left && g_paired.contains(right)) {
			return right;
		}
		const auto oneHanded = [](int a_type) { return a_type >= 1 && a_type <= 4; };
		return oneHanded(right) && oneHanded(left) && right != left && g_paired.contains(kMixedPair) ? kMixedPair : -1;
	}

	bool Fists(RE::PlayerCharacter* a_player)
	{
		if (!a_player || a_player->GetWeaponState() != RE::WEAPON_STATE::kDrawn) {
			return false;
		}
		// пустая рука или «оружие» без оружия (H2H); заклинание, щит, факел — уже не кулаки
		const auto empty = [](const RE::TESForm* a_form) {
			const auto weapon = a_form ? a_form->As<RE::TESObjectWEAP>() : nullptr;
			return !a_form || (weapon && weapon->IsHandToHandMelee());
		};
		return empty(a_player->GetEquippedObject(false)) && empty(a_player->GetEquippedObject(true));
	}
}
