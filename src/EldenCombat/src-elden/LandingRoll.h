#pragma once

namespace EldenControls
{
	// Only armed when a dodge cancels an EC landing. IsDodging drops in Post_DodgeState
	// while STB still owns horizontal motion. Wait for its RollStop and a free graph.
	struct LandingRoll
	{
		bool active = false;
		bool seen = false;
		bool stopped = false;
		float elapsed = 0.0f;

		void Advance(float a_delta, bool a_inGraph, bool a_requestPending)
		{
			if (!active) {
				return;
			}
			seen |= a_inGraph;
			if (a_delta > 0.0f) {
				elapsed += a_delta;
			}
			// Match STB MoveOutTick's game-time fallbacks for a refused RollStart,
			// a natural clip exit without an external RollStop and a stuck graph.
			if (elapsed >= 1.10f || (!a_requestPending && !a_inGraph &&
			        (stopped || elapsed >= (seen ? 0.85f : 0.30f)))) {
				*this = {};
			}
		}
	};
}
