#pragma once

#include <cstdint>

namespace RE
{
	class Actor;
}

namespace STB::EldenCompatibility
{
	// Версия ABI задана именем экспорта. Указатели принадлежат плагину на весь сеанс.
	inline constexpr char kExportV1[] = "STBEldenCombat_GetCompatibilityV1";

	struct V1
	{
		std::uint32_t size;
		bool (*canDodgeLanding)();
		bool (*prepareLandingDodge)();
		bool (*hasAuthoredMotion)(RE::Actor*);
		bool (*canMoveOut)(RE::Actor*);
	};

	using GetV1 = const V1* (*)();
}
