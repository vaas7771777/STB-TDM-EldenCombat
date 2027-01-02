#pragma once

// Комбо и шаг вперед ударов в духе Elden Combat на ванильном графе (только сборка Elden, профиль TSWElden).
// - Комбо: счетчики шага серий игрока — глобалки TSW_Rules.esp: легкая TSW_EldenLight 0x915, силовая TSW_EldenHeavy 0x916,
//   парный удар двумя мечами TSW_EldenPaired 0x917, удар левой TSW_EldenLeft 0x918. В них лежит шаг СЛЕДУЮЩЕГО удара; OAR по ним
//   выбирает клип EC (сабмоды <Класс> Light2…, Heavy2…, Paired2…, Left2… мода TSW EC Weapons, tools/gen_ec_anims.py). Удар другого
//   вида начинает свою серию с 1, без атаки ResetDelay секунд — все с 1.
// - Классы: какое оружие каким классом EC бьет и сколько шагов в его сериях — TSW_EC_Movesets.ini мода с клипами (пишет
//   генератор). Легкая и силовая — класс оружия в правой (на мече — класс пробы, если глобалка TSW_EldenMovesetTest 0x919 > 0),
//   удар левой — класс оружия в левой, парный — класс [Paired].
// - Шаг вперед: легкой атаке ванильный граф не включает движение от анимации (bAllowRotation ставит модификатор только в
//   силовой и атаке со спринта), и выпад клипа (аннотации AMR) не применяется. Пока идет легкая атака ближнего боя (и удар
//   левой, и парный), модуль держит bAllowRotation = true: движок (Actor::UpdateMotionDrivenState 36364) переводит игрока в
//   «движение от анимации, поворот от управления», как в силовой.
// TSW_Elden.ini [Combo]; без файла модуль выключен.
// Шаг ставится перед подачей удара (PrepareStep из EldenControls) и не меняется, пока удар идет: варианты блендера, которые граф
// включает посреди удара, OAR берет с тем же шагом. Во время атаки каналы графа Speed/Direction игрока — 0 ([Combo] PinBlend):
// легкая играет один вариант «с места», а не смесь «на ходу/бегом/назад» (игрок играет ветку *NPC графа, без Intro).
namespace EldenCombo
{
	// вид удара: своя серия у каждого
	enum class Kind
	{
		kLight,   // правая, ЛКМ
		kHeavy,   // правая силовая
		kLeft,    // левой рукой (ПКМ, в левой одноручное)
		kPaired,  // двумя мечами (ПКМ)
	};

	// kDataLoaded: глобалки TSW_Rules.esp, классы оружия и хук кадра игрока
	void Install();
#ifdef TSW_STB_PORT
	void PreparePoseSync();
#endif

	// Перед подачей удара (нажатие ЛКМ движку, удар из буфера): глобалка шага этого вида — следующий шаг серии или 1; у силовой —
	// заряд (TSW_EldenCharge 0x91B = 1, пока ПКМ зажата и у класса есть клип заряда); смешивание старта удара (blendAttackCombo
	// графа, патч tswblend) — по клипу этого удара (TSW_EC_Movesets.ini Blend*, длины из TAE Elden Ring)
	void PrepareStep(Kind a_kind, float a_pressedAt = -1.0f);

	// Заряженная силовая (как в Elden Combat): ПКМ держали до конца окна заряда — множители этого удара игрока (ChargeDamage* /
	// ChargeBalance* из разметки EC: mv и poise клипа заряда к быстрому). Не игрок или удар не заряжен — 1
	float ChargeDamageMult(RE::Actor* a_attacker);
	float ChargeBalanceMult(RE::Actor* a_attacker);

#ifdef TSW_STB_PORT
	struct PowerDamage
	{
		float sprint{ 1.5f };
		float jump{ 1.5f };
		float ground{ 1.3f };
		float fullCharge{ 2.5f };
	};
	const PowerDamage& PowerDamageTargets();
	float ChargeFraction(RE::Actor* a_attacker);
	struct DamageStep
	{
		const RE::BGSAttackData* attack{};
		const std::string* moveset{};
		float scale{ 1.0f };
		float holdWindow{};
		int step{};
		Kind kind{};
		bool finisher{};
		bool sprint{};
		std::uint64_t sequence{};
		float firstStepScale{};  // нижняя граница урона обычного спринта учитывает настройку первого шага
		float heavyWeights[2]{};  // Live Heavy1/Heavy2 settings for power sprints only.
	};
	DamageStep CurrentDamageStep(RE::PlayerCharacter* a_player, const RE::BGSAttackData* a_attack);
	const std::string* AttackMoveset(Kind a_kind);
	bool TraceEnabled();
	void InstallDamageMenu();
	void TrackAcceptedAttack(RE::PlayerCharacter* a_player);
	void EndHeavyPress();
	void RestoreRejectedAttack(RE::PlayerCharacter* a_player);
	void ClearTransient();
#endif

	// Атаки нет, а клип силовой (любого из пяти состояний) еще гаснет в графе: новая силовая сейчас попала бы в него эхом — клип
	// перемотается, OAR оставит файл прошлого шага. Буфер ждет, пока клип погаснет (0,2–0,4 с)
	bool PowerClipFading(RE::PlayerCharacter* a_player);
#ifdef TSW_STB_PORT
	bool SprintAttackClipActive(RE::PlayerCharacter* a_player);
	void Interrupt(const char* a_reason);
#endif
	// То же для любого удара: атаки нет, а клип удара (имя с «Attack») еще гаснет — удар из простоя граф подал бы эхом (новая
	// серия играла файл последнего шага, заход 2026-11-23 17:09:56). Буфер ждет
	bool AttackClipFading(RE::PlayerCharacter* a_player);

	// Тип оружия как у условия OAR IsEquippedType: 0 кулаки, 1 меч, 2 кинжал, 3 топор, 4 булава, 5 двуручный меч, 6 секира,
	// 7 лук, 8 посох, 9 арбалет, 10 молот; -1 — не оружие
	int WeaponType(const RE::TESForm* a_form);

	// у этого типа оружия есть класс EC (TSW_EC_Movesets.ini [Weapons]): его удары заменены клипами EC
	bool HasMoveset(int a_type);

	// оружие наголо и в обеих руках ничего (кулаки): тип 0, класс fist
	bool Fists(RE::PlayerCharacter* a_player);

	// в обеих руках оружие одного типа, у которого есть парные удары ([Paired] TSW_EC_Movesets.ini): этот тип; два одноручных
	// разного типа при [Paired] Mixed — 100; иначе -1
	int PairedType(RE::PlayerCharacter* a_player);
}
