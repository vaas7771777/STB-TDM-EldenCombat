#pragma once

#include <algorithm>
#include <atomic>
#include <cstdint>

namespace Spellsword
{
	// Key codes are DirectInput scans, with 256 added to mouse button indices.
	struct Key
	{
		std::uint16_t code;
		const char* name;
	};
	inline constexpr Key keys[]{
		{ 259, "Мышь 4" }, { 260, "Мышь 5" }, { 258, "Средняя кнопка мыши" },
		{ 34, "G" }, { 35, "H" }, { 48, "B" }, { 49, "N" }, { 21, "Y" },
		{ 22, "U" }, { 24, "O" }, { 37, "K" }, { 38, "L" }, { 47, "V" },
		{ 46, "C" }, { 33, "F" }, { 19, "R" }, { 16, "Q" }, { 20, "T" },
		{ 42, "Левый Shift" }, { 54, "Правый Shift" }, { 29, "Левый Ctrl" },
		{ 157, "Правый Ctrl" }, { 184, "Правый Alt" }, { 26, "[" }, { 27, "]" },
		{ 39, ";" }, { 40, "'" }, { 51, "," }, { 52, "." }, { 53, "/" }
	};
	static_assert(std::size(keys) <= 32);
	inline constexpr int delays[]{ 150, 200, 250, 300 };
	inline constexpr auto path = "Data/SKSE/Plugins/STB_EldenSpellsword.ini";

	struct Options
	{
		std::uint16_t key{ keys[0].code };
		std::uint16_t delay{ 200 };
		std::uint16_t separate{ 0 };
		std::uint16_t reserved{ 0 };
		bool operator==(const Options&) const = default;
	};
	inline std::atomic<Options> requested{ Options{} };
	inline std::atomic<std::uint32_t> occupied{ 0 };
	inline std::atomic_bool conflict{ false };

	inline int Index(std::uint16_t a_key)
	{
		for (int i = 0; i < static_cast<int>(std::size(keys)); ++i) {
			if (keys[i].code == a_key)
				return i;
		}
		return -1;
	}

	inline void Load()
	{
		Options opt;
		const auto key = ::GetPrivateProfileIntA("Spellsword", "SpellKey", opt.key, path);
		const auto delay = ::GetPrivateProfileIntA("Spellsword", "HoldMs", opt.delay, path);
		if (key <= 0x107 && Index(static_cast<std::uint16_t>(key)) >= 0)
			opt.key = static_cast<std::uint16_t>(key);
		if (std::ranges::find(delays, static_cast<int>(delay)) != std::end(delays))
			opt.delay = static_cast<std::uint16_t>(delay);
		opt.separate = ::GetPrivateProfileIntA("Spellsword", "SeparateKey", 0, path) == 1;
		requested.store(opt);
	}

	enum class Attack { none, light, heavy };
	struct Press
	{
		bool waiting{};
		bool heavy{};

		Attack Sample(bool a_down, bool a_pressed, float a_duration, int a_delay)
		{
			if (a_down) {
				waiting = true;
				heavy = false;
				return Attack::none;
			}
			if (!a_pressed)
				heavy = false;
			if (!waiting)
				return Attack::none;
			if (a_duration >= static_cast<float>(a_delay) / 1000.f) {
				waiting = false;
				heavy = a_pressed;
				return Attack::heavy;
			}
			if (!a_pressed) {
				waiting = false;
				return Attack::light;
			}
			return Attack::none;
		}
	};
}
