#pragma once

#include <algorithm>
#include <string_view>

namespace AttackSpeed
{
	// SprintAttackMotion copies the current ATKD after the graph starts.
	inline constexpr std::string_view SourceEvent(std::string_view event)
	{
		constexpr std::string_view suffix = "_TSWElden";
		if (event.ends_with(suffix))
			event.remove_suffix(suffix.size());
		return event;
	}

	inline constexpr bool LightSprint(std::string_view event)
	{
		return event == "attackStartSprint" || event == "attackStartSprintLeftHand";
	}

	struct Pair
	{
		std::string_view event;
		bool humanoid;
		bool sneaking;
		bool power;
		bool jump;

		// STB 3.2.12 boosts both channels. A light jump reuses attackStartDualWield.
		bool RemoveBonus() const
		{
			const auto source = SourceEvent(event);
			return humanoid && !sneaking && !power && !jump &&
			       (source == "attackStartDualWield" || LightSprint(source));
		}
	};

	inline float Playback(float channel, bool removeBonus, bool capLeft, float reference)
	{
		const float rate = removeBonus ? channel / 1.30f : channel;
		// Keep EC's existing left-hand limit on DualWield only, never on a sprint.
		return capLeft ? std::min(rate * 0.72f, reference * 0.82f) : rate;
	}
}
