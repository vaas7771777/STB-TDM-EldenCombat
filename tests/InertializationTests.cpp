#include "../src/EldenCombat/src-elden/Inertialization.h"

#include <cassert>
#include <iostream>
#include <limits>
#include <numbers>

using namespace Inertia;

Quat Z(float degrees)
{
	const float a = degrees * std::numbers::pi_v<float> / 360.f;
	return { 0, 0, std::sin(a), std::cos(a) };
}

float Degrees(Quat q)
{
	if (q.w < 0.f)
		q = q.Scale(-1.f);
	return 360.f * std::atan2(q.z, q.w) / std::numbers::pi_v<float>;
}

int main()
{
	for (auto name : { "NPC L Hand [LHnd]", "NPC R Forearm [RLar]", "NPC Spine2 [Spn2]", "NPC R UpperarmTwist1 [RUt1]" })
		assert(UpperBody(name));
	for (auto name : { "NPC Root [Root]", "NPC Pelvis [Pelv]", "NPC L Foot [Lft ]", "NPC COM [COM ]", "Weapon", "Shield", "NPC R Finger11 [RF11]" })
		assert(!UpperBody(name));

	for (int fps : { 30, 60, 90, 120, 144, 240 }) {
		const float dt = 1.f / fps;
		Smoother s;
		auto step = [&](Phase phase, Quat q, float interval = 0.f) {
			return s.Step(std::array{ q, q.Scale(-1) }, phase, interval ? interval : dt, 0.080f);
		};
		assert(!step(Phase::Idle, Z(0)));
		assert(!step(Phase::Idle, Z(0)));
		assert(!step(Phase::Draw, Z(0).Scale(-1)));
		assert(step(Phase::Draw, Z(60)));
		float angle = Degrees(s.joints[0].last);
		assert(angle > 0 && angle < 30);
		for (int i = 2; i < fps; ++i) {
			const bool changed = step(Phase::Draw, Z(60));
			assert(std::abs(s.joints[0].last.Dot(s.joints[1].last) + 1.f) < 1e-5f);
			const float next = Degrees(s.joints[0].last);
			assert(next >= angle - 0.001f && next <= 60.001f);
			angle = next;
			if (i*dt > 0.08001f)
				assert(!changed);
		}
		assert(!step(Phase::Draw, Z(-70)));  // no filtering inside the clip
		assert(!step(Phase::Contact, Z(60)));
		assert(!step(Phase::Recovery, Z(60)));
		assert(step(Phase::Draw, Z(-20)));   // next combo step
		assert(step(Phase::Idle, Z(90)));    // interrupted
		assert(!step(Phase::Contact, Z(15)));
		assert(std::abs(Degrees(s.joints[0].last) - 15) < .001f);
		assert(step(Phase::Idle, Z(-45)));
		assert(!step(Phase::Other, Z(0)));   // bow or bash
		assert(!step(Phase::Idle, Z(70)));
		assert(step(Phase::Air, Z(30)));
		assert(step(Phase::Landing, Z(-50)));
		assert(!step(Phase::Idle, Z(90), .1f));
		assert(!step(Phase::Draw, Z(0)));
		assert(!step(Phase::Idle, { 0, 0, 0, 0 }));
		assert(!step(Phase::Idle, { std::numeric_limits<float>::quiet_NaN(), 0, 0, 1 }));
		assert(!step(Phase::Idle, Z(179)));
		assert(!step(Phase::Draw, Z(-179)));
		s = {};
		assert(!step(Phase::Idle, Z(0)));
		assert(step(Phase::Draw, Z(6)));
		assert(Degrees(s.joints[0].last) > 5);
		assert(s.strength > 0.f && s.strength < .1f);
		s = {};
		assert(!step(Phase::Idle, Z(0)));
		assert(step(Phase::Draw, Z(179)));
		assert(step(Phase::Draw, Z(-179)));
		assert(s.joints[0].last.z > 0);
		s = {};
		assert(!step(Phase::Idle, Z(-120*dt)));
		assert(!step(Phase::Idle, Z(0)));
		assert(step(Phase::Draw, Z(45)));
		assert(Degrees(s.joints[0].last) > 0);
		assert(s.joints[0].halfSpeed > 1.f && s.joints[0].halfSpeed < 1.1f);
	}
	std::cout << "Inertialization tests passed at 30, 60, 90, 120, 144, 240 Hz\n";
}
