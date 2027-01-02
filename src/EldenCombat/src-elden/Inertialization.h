#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <span>
#include <string_view>

namespace Inertia
{
	// Only local rotations. The graph retains full control of root motion,
	// pelvis, foot placement, equipment attachments and all translations.
	inline bool UpperBody(std::string_view name)
	{
		if (name.starts_with("NPC Spine") || name == "NPC Neck [Neck]" || name == "NPC Head [Head]")
			return true;
		if (!name.starts_with("NPC L ") && !name.starts_with("NPC R "))
			return false;
		name.remove_prefix(6);
		return name.starts_with("Clavicle [") || name.starts_with("UpperArm [") ||
		       name.starts_with("UpperarmTwist") || name.starts_with("Forearm") || name.starts_with("Hand [");
	}

	struct Quat
	{
		float x{}, y{}, z{}, w{ 1 };

		float Dot(Quat b) const { return x*b.x + y*b.y + z*b.z + w*b.w; }
		Quat Scale(float s) const { return { x*s, y*s, z*s, w*s }; }
		Quat Unit() const { return Scale(1.f / std::sqrt(Dot(*this))); }
		Quat Inverse() const { return { -x, -y, -z, w }; }
		Quat operator*(Quat b) const
		{
			return { w*b.x + x*b.w + y*b.z - z*b.y, w*b.y - x*b.z + y*b.w + z*b.x,
			         w*b.z + x*b.y - y*b.x + z*b.w, w*b.w - x*b.x - y*b.y - z*b.z };
		}
	};

	enum class Phase { Idle, Draw, Contact, Recovery, Air, Landing, Other };

	struct Joint
	{
		Quat last{}, previous{}, origin{}, destination{};
		float halfSpeed{}, ax{}, ay{}, az{};

		// Extrapolate the last two displayed poses with exponentially decaying
		// angular velocity. Work on the shortest arc, including q -> -q.
		Quat Predict(float t) const
		{
			const float angle = halfSpeed * (-std::expm1(-40.f*t) / 40.f);
			const float s = std::sin(angle);
			return Quat{ ax*s, ay*s, az*s, std::cos(angle) } * origin;
		}

		void Capture(float prevDt)
		{
			Quat delta = last * previous.Inverse();
			if (delta.w < 0.f)
				delta = delta.Scale(-1.f);
			const float length = std::sqrt(delta.x*delta.x + delta.y*delta.y + delta.z*delta.z);
			const float inv = length > 1e-6f ? 1.f / length : 0.f;
			ax = delta.x * inv;
			ay = delta.y * inv;
			az = delta.z * inv;
			halfSpeed = std::min(5.f, std::atan2(length, delta.w) / prevDt);
			origin = last;
		}

		Quat Blend(Quat target, float t, float weight)
		{
			const Quat from = Predict(t);
			// Keep the chosen arc if the moving destination crosses 180 degrees.
			destination = destination.Dot(target) < 0.f ? target.Scale(-1.f) : target;
			const Quat a = from.Scale(1.f - weight);
			const Quat b = destination.Scale(weight);
			const Quat mixed{ a.x+b.x, a.y+b.y, a.z+b.z, a.w+b.w };
			return mixed.Dot(mixed) > 1e-8f ? mixed.Unit() : target;
		}
	};

	struct Smoother
	{
		static constexpr std::size_t kMaxJoints = 32;
		std::array<Joint, kMaxJoints> joints{};
		Phase lastPhase{ Phase::Other };
		std::size_t lastCount{};
		float prevDt{}, armed{}, elapsed{}, strength{};
		bool active{};

		// A single clock for both arms, including the support hand. The graph
		// may switch a frame after the attack state. Detect one discontinuity
		// in that window, leaving already continuous ClipBlend changes alone.
		bool Step(std::span<const Quat> raw, Phase phase, float dt, float duration)
		{
			if (raw.empty() || raw.size() > kMaxJoints || !(dt > 0.f && dt <= 0.05f) ||
			    phase == Phase::Other || !(duration > 0.f)) {
				*this = {};
				return false;
			}
			for (auto q : raw) {
				const float n = q.Dot(q);
				if (!(n > 0.9f && n < 1.1f)) {
					*this = {};
					return false;
				}
			}
			const bool ready = lastCount == raw.size();
			if (!ready || phase == Phase::Contact || phase == Phase::Recovery) {
				active = false;
				armed = 0.f;
			} else if (phase != lastPhase) {
				active = false;
				armed = 0.045f;
			}
			if (armed > 0.f) {
				// Fade in between 3 and 20 degrees. A small mismatch should not
				// slow a fast wind-up and force the arms to catch up later.
				constexpr float start = 0.9996573f;  // cos(3 degrees / 2)
				constexpr float full = 0.9848078f;   // cos(20 degrees / 2)
				float minDot = 1.f;
				for (std::size_t i = 0; i < raw.size(); ++i) {
					auto& j = joints[i];
					j.Capture(prevDt);
					j.destination = j.Predict(dt);
					minDot = std::min(minDot, std::abs(j.destination.Dot(raw[i].Unit())));
				}
				strength = std::clamp((start - minDot) / (start - full), 0.f, 1.f);
				active = strength > 0.f;
				armed = active ? 0.f : armed - dt;
				elapsed = 0.f;
			}
			lastPhase = phase;
			lastCount = raw.size();
			prevDt = dt;
			if (active) {
				elapsed += dt;
				active = elapsed < duration;
			}
			const float t = active ? elapsed / duration : 1.f;
			const float weight = 1.f - strength * (1.f - t*t*(3.f - 2.f*t));
			for (std::size_t i = 0; i < raw.size(); ++i) {
				auto& j = joints[i];
				const auto target = raw[i].Unit();
				j.previous = ready ? j.last : target;
				j.last = active ? j.Blend(target, elapsed, weight) : target;
			}
			return active;
		}
	};
}
