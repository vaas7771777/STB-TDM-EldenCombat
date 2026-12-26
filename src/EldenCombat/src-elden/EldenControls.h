#pragma once

// Раскладка как в Elden Combat (только сборка Elden, профиль TSWElden): ЛКМ — обычная атака, ПКМ — силовая на нажатии, блок —
// на клавише. Только когда в правой руке оружие ближнего боя, а в левой нет оружия и заклинания (двуручное, одноручное со щитом,
// факелом или пустой левой). Настройки — TSW_Elden.ini [EldenControls]; без файла ничего не ставится.
//
// Буфер ввода как в EC: нажатие во время замаха, взмаха и попадания (состояние атаки kDraw…kHit) запоминается и подается, когда
// открылось окно комбо (kNextAttack — AttackWinStart, в клипах EC это кадр cancelLight) или атака кончилась. Ванильный граф
// пускает следующую легкую уже с weaponSwing. Из силовой в атаки ведут переходы патча tswblend (gen_tsw_blend.py); если граф
// трижды не принял удар (поведение без патча) — силовую обрываем (attackStop / PowerAttackStop и AttackStopHandler 41733, как
// уворот в DodgeCancel) и подаем следующий удар.
namespace EldenControls
{
	// На kDataLoaded, после DualSpin::Install: перехват ProcessButton обработчика атаки поверх раскрутки.
	void Install();

	// Идет удар в прыжке (патч tswjump, [EldenControls] JumpAttack): он не шаг комбо, движение в воздухе ведет физика прыжка.
	bool JumpAttacking();

	// В STB первое лицо использует штатное движение даже при смене камеры посреди удара.
	inline bool UseAttackMotion()
	{
#ifdef TSW_STB_PORT
		const auto camera = RE::PlayerCamera::GetSingleton();
		return camera && !camera->IsInFirstPerson();
#else
		return true;
#endif
	}

#ifdef TSW_STB_PORT
	// One attack from the accepted airborne input through the landing clip.
	struct JumpDamage
	{
		bool active{};
		bool power{};
		std::uint8_t hits{ 1 };
		std::uint8_t swings{ 1 };
	};
	JumpDamage CurrentJumpDamage();
	bool IsDodging(RE::PlayerCharacter* a_player);
	extern "C" __declspec(dllexport) bool STBEldenCombatCanDodgeLanding();
	extern "C" __declspec(dllexport) bool STBEldenCombatPrepareLandingDodge();
	bool JumpLanding();
	void StopBlockSprint(RE::PlayerCharacter* a_player);
	bool DeferBlockSprint(RE::PlayerCharacter* a_player);
	float InputClock();
	void ClearTransient();
#endif

	// ПКМ мыши (силовая, [EldenControls] RmbPower) сейчас зажата: заряд силовой (EldenCombo)
	bool HeavyHeld();
}
