#pragma once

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

		// The jump controller reuses attackStartDualWield.
		bool Light() const
		{
			const auto source = SourceEvent(event);
			return humanoid && !power && !jump &&
			       (source == "attackStartDualWield" || LightSprint(source));
		}

		bool RemoveBonus() const { return Light() && !sneaking; }
	};

	// The DLC backhand clips have a neutral time base (60 samples/s).
	// They share a moveset with a test sword and are not stretched like
	// the standard dagger clips, even when the equipped record is a dagger.
	inline constexpr float GroundReference(std::string_view moveset, float weaponReference)
	{
		return moveset == "erdlc_backhandblade" ? 1.f : weaponReference;
	}

	struct Rates
	{
		float playback;
		float baseline;

		// Paired damage uses playback / baseline. Scaling only playback
		// would compensate slower attacks with 25% more damage per hit.
		bool ApplyGroundSpeed(std::string_view moveset)
		{
			if (moveset != "dagger")
				return false;
			constexpr float daggerSpeed = 0.80f;
			playback *= daggerSpeed;
			baseline *= daggerSpeed;
			return true;
		}
	};

	struct PairTiming
	{
		float series{ 1.f };
		float sprint{ 1.f };
	};

	inline Rates LightPairRates(float speed, float record, float leftReference, PairTiming timing, bool sprint, bool removeBonus)
	{
		// STB averages the weapons before applying the intrinsic bonus. Preserve
		// other effects and use the same weapon timing regardless of graph channel.
		const float rate = speed / record / (removeBonus ? 1.30f : 1.f);
		const float baseline = rate * leftReference;
		return { baseline * (sprint ? timing.sprint : timing.series), baseline };
	}
}
