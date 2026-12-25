#pragma once

// Выключатели модулей плагина. Только сборка Elden (TSW_ELDEN, src-elden/Modules.cpp): TSW_Modules.ini, секция [Modules].
// 1 — модуль работает, 0 — не ставится, auto — работает, пока не установлен Elden Combat (Data/SKSE/Plugins/EldenCombat.dll):
// этот мод сам ведет атаки, уворот, блок, равновесие, выносливость и попадания, и наши модули на тех же местах ему мешают.
// Ключа нет — модуль работает. В обычной сборке (профиль Default) все модули всегда стоят, ini не читается.
namespace Modules
{
#if defined(TSW_ELDEN) || defined(TSW_STB_PORT)
	// Блок Skyrim («Left Attack/Block») на клавишу клавиатуры a_key (DirectX scan code); a_keepMouse — кнопка мыши тоже остается
	// (раскладка как в Elden Combat: ПКМ ее событие разбирает EldenControls). Правка в памяти, после загрузки данных.
	void SetBlockKey(int a_key, bool a_keepMouse);
#endif
#ifdef TSW_ELDEN
	// Читает ini и ищет Elden Combat. Звать первым в SKSE_PLUGIN_LOAD.
	void Load();

	// Ставить ли модуль a_key (имя ключа в [Modules]). Ответ пишется в лог один раз на ключ.
	[[nodiscard]] bool On(const char* a_key);

	[[nodiscard]] bool EldenCombat();

	// С Elden Combat переносит блок Skyrim («Left Attack/Block») на клавишу [EldenCombat] BlockKey и снимает его с мыши: ПКМ
	// остается тяжелой атаке мода (он не берет кнопку, занятую атакой Skyrim). Правка в памяти, ControlMap_Custom.txt в корне
	// игры общий для всех профилей MO2 и не меняется, пока раскладку не сохранят в меню игры. Звать после загрузки данных.
	void ApplyEldenControls();

#else
	inline void Load() {}
	[[nodiscard]] inline bool On(const char*) { return true; }
	[[nodiscard]] inline bool EldenCombat() { return false; }
#endif
}
