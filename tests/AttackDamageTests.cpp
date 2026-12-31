// Standalone C++20. No Skyrim process, CommonLib or SKSE required.
#include "../src/EldenCombat/src-stb/AttackDamage.h"
#include "../src/EldenCombat/src-stb/AttackSpeed.h"

#include <cstdlib>
#include <initializer_list>
#include <iostream>
#include <limits>

using namespace AttackDamage;

namespace
{
	int checks{};

	void Check(bool condition, std::string_view test)
	{
		++checks;
		if (!condition) {
			std::cerr << "Failed: " << test << '\n';
			std::exit(1);
		}
	}

	void Near(float actual, float expected, std::string_view test)
	{
		Check(std::abs(actual - expected) < .0001f, test);
	}

	void Pair(std::string_view name, std::initializer_list<Cycle> solo, std::initializer_list<Cycle> paired)
	{
		const auto w = Find(name);
		Check(w != nullptr, name);
		const auto dps = [w](std::initializer_list<Cycle> clips, bool dw, float speed, float bonus) {
			float total = 0.f, time = 0.f;
			float first = 0.f, previous = 0.f;
			std::size_t step = 0;
			for (auto clip : clips) {
				const float weight = 1.f + static_cast<float>(step++) * .05f;
				const float scale = ComboStep(weight, dw, false, bonus);
				clip.Light(*w, step == clips.size(), dw, speed);
				const float damage = Strike{ scale, 1.f, clip }.Scale() * static_cast<float>(clip.hits);
				if (dw) {
					if (step == 1)
						first = damage;
					Check(damage > previous, "paired total must rise on every step");
					Near(damage, first * weight, "paired finisher keeps its configured multiplier");
					previous = damage;
				}
				total += damage;
				time += clip.window / speed;
			}
			return total / time;
		};
		const float baseline = dps(solo, false, 1.f, kDefaultPairedDamage);
		for (float rate : { .72f, .82f, 1.f, 1.30f, w->timing.series }) {
			Near(dps(paired, true, rate, 1.f), baseline, "PairedDamage=1 restores previous DPS");
			Near(dps(paired, true, rate, kDefaultPairedDamage), baseline * 1.20f, name);
		}
	}

	void PairedSpeed()
	{
		using AttackSpeed::LightPairRates;
		// The engine switches from the race's sprint record to EC's private copy,
		// then to a numbered DualWield step. The STB channel is fresh on every call.
		for (const auto event : { "attackStartSprintLeftHand", "attackStartSprintLeftHand_TSWElden",
		         "attackStartDualWield", "attackStartSprint", "attackStartSprint_TSWElden" }) {
			AttackSpeed::Pair pair{ event, true, false, false, false };
			Check(pair.RemoveBonus(), event);
			for (const float solo : { .75f, 1.f, 1.322f, 2.479f }) {
				const float boosted = solo * 1.3f;
				Near(LightPairRates(boosted, 1.f, 1.f, {}, false, pair.RemoveBonus()).playback, solo, "keep independent speed effects");
				Near(LightPairRates(boosted, 1.f, 1.f, {}, true, false).playback, boosted, "no double division in stealth");
			}
			pair.sneaking = true;
			Check(!pair.RemoveBonus(), "no STB bonus in stealth");
			pair.sneaking = false;
			pair.power = true;
			Check(!pair.RemoveBonus(), "power attack flag");
			pair.power = false;
			pair.jump = true;
			Check(!pair.RemoveBonus(), "jump reuses ground attack data");
			pair.jump = false;
			pair.humanoid = false;
			Check(!pair.RemoveBonus(), "non-humanoid multiplier differs");
		}
		for (const auto event : { "", "attackStart", "attackStartLeftHand", "attackPowerStartDualWield",
		         "attackPowerStart_SprintLeftHand_TSWElden", "attackPowerStart_2HMSprint", "attackStartSprintOther" })
			Check(!AttackSpeed::Pair{ event, true, false, false, false }.RemoveBonus(), event);
		// Longsword trace. The corrected right channel is also the solo reference.
		const float right = LightPairRates(1.719f, 1.f, 1.f, {}, false, true).playback;
		Near(right, 1.3223077f, "recorded dual speed without intrinsic bonus");
		const auto w = Find("erdlc_lightgreatsword1h");
		Check(w != nullptr, "longsword windows");
		Cycle before{ 2, 1.f }, after{ 2, 1.f };
		before.Light(*w, false, true, 1.719f / right);
		after.Light(*w, false, true, right / right);
		const float step = ComboStep(1.f, true, false, kDefaultPairedDamage);
		Near(Strike{ step, 1.f, after }.Scale() * 2.f, w->pairedBase * 1.20f, "full paired damage after speed correction");
		Near(after.Share() * right, before.Share() * 1.719f, "same ideal DPS at lower stamina use per second");
	}

	void DaggerSpeed()
	{
		const auto w = Find("dagger");
		Check(w != nullptr, "dagger windows");
		// 0001397E from the STB trace. The same factor applies after the
		// individual clip corrections, with or without a separate speed buff.
		for (float buff : { .75f, 1.f, 1.3f, 2.4f }) {
			const float base = 1.40f * 1.30f / 1.35f * buff;
			AttackSpeed::Rates solo{ base, base };
			Check(solo.ApplyGroundSpeed("dagger"), "solo light and power");
			Near(solo.playback, base * .8f, "dagger single-hand playback");
			Near(solo.baseline, solo.playback, "dagger single-hand reference");
			for (bool sprint : { false, true }) {
				auto pair = AttackSpeed::LightPairRates(1.82f * buff, 1.35f, 1.3f, w->timing, sprint, true);
				const auto before = pair;
				Check(pair.ApplyGroundSpeed(w->name), "dagger pair");
				Near(pair.playback, before.playback * .8f, "dagger paired playback");
				Near(pair.baseline, solo.baseline, "dagger paired reference");
				if (sprint)
					continue;
				for (unsigned hits : { 2u, 3u }) {
					Cycle oldClip{ hits }, newClip{ hits };
					oldClip.Light(*w, false, true, before.playback / before.baseline);
					newClip.Light(*w, false, true, pair.playback / pair.baseline);
					Near(newClip.Share(), oldClip.Share(), "no compensation for slower dagger attacks");
					Near(newClip.Share() * hits * kDefaultPairedDamage, w->pairedBase * 1.2f / 1.4f, "paired bonus retained");
				}
			}
		}
		for (const auto& other : references) {
			if (other.name == "dagger")
				continue;
			AttackSpeed::Rates rates{ 1.8f, 1.3f };
			Check(!rates.ApplyGroundSpeed(other.name), other.name);
			Near(rates.playback, 1.8f, other.name);
			Near(rates.baseline, 1.3f, other.name);
		}
	}

	void TantoSpeed()
	{
		using namespace AttackSpeed;
		const auto w = Find("erdlc_backhandblade");
		Check(w != nullptr, "tanto windows");
		Near(GroundReference(w->name, 1.f), 1.f, "DLC test sword stays neutral");
		for (const auto& other : references)
			if (other.name != w->name)
				Near(GroundReference(other.name, 1.3f), 1.3f, other.name);

		// 0E016DD9 and 0001397E both have speed 1.35 and base damage 40.
		// Full light chains have six single hits with identical step weights.
		for (float buff : { .75f, 1.f, 1.3f, 2.4f }) {
			const float channel = 1.4f * buff;
			const float ref = GroundReference(w->name, 1.3f);
			Rates solo{ channel * ref / 1.35f, channel * ref / 1.35f };
			Check(!solo.ApplyGroundSpeed(w->name), "no second dagger slowdown on tanto");
			Near(solo.playback, channel / 1.35f, "neutral backhand clip rate");
			const float daggerDps = 40.f * 6.75f * (channel * 1.3f / 1.35f * .8f) / 4.24666f;
			const float tantoDps = 40.f * 6.75f * solo.playback / 4.11f;
			Check(std::abs(tantoDps / daggerDps - 1.f) < .01f, "tanto and dagger DPS within one percent");
			for (bool sprint : { false, true }) {
				const auto pair = LightPairRates(1.82f * buff, 1.35f, ref, w->timing, sprint, true);
				Near(pair.playback, solo.playback, "both tanto channels keep the solo clock");
				Near(pair.baseline, solo.baseline, "paired damage reference follows playback");
				if (sprint)
					continue;
				Cycle clip{ 2 };
				clip.Light(*w, false, true, pair.playback / pair.baseline);
				Near(clip.Share() * 2.f, w->pairedBase, "tanto damage per contact preserved");
				const float pairedDps = 40.f * 6.75f * clip.Share() * 2.f * kDefaultPairedDamage * pair.playback / 5.01f;
				Near(pairedDps / tantoDps, 1.2f, "paired tanto keeps its 20 percent bonus");
			}
		}
	}

	void PairedClock(std::string_view name, float reference, float ground, float run, float groundFrames, float runFrames)
	{
		const auto w = Find(name);
		Check(w && w->pairedBase > 0.f, name);
		// Rust/Bevy cancel_left is in 30 fps action frames. A buff applies
		// equally on both clips. Neither channel should hit a fixed ceiling.
		for (float buff : { .7f, 1.f, 1.28f, 2.4f }) {
			const auto series = AttackSpeed::LightPairRates(1.30f * buff, 1.f, reference, w->timing, false, true);
			const auto sprint = AttackSpeed::LightPairRates(1.30f * buff, 1.f, reference, w->timing, true, true);
			Near(ground / series.playback * buff, groundFrames / 30.f, name);
			Near(run / sprint.playback * buff, runFrames / 30.f, name);
			Near(series.playback / series.baseline, w->timing.series, "use the pre-correction baseline for damage");
			Near(series.baseline, sprint.baseline, "sprint to standing");
		}
	}

	void LightSprint()
	{
		for (const auto& w : references) {
			for (bool paired : { false, true }) {
				if (paired && w.pairedBase == 0.f)
					continue;
				for (float weight : { .25f, 1.f, 1.35f }) {
					const float step = ComboStep(weight, paired, false, kDefaultPairedDamage);
					const float expected = step * (paired ? w.pairedBase / w.timing.series : w.firstLight);
					for (unsigned hits = 1; hits <= 4; ++hits) {
						Cycle sprint{ hits, w.sprint[0] * .7f };
						sprint.Sprint(w, false, paired, step);
						const float total = std::max(hits == 1 ? 1.f : .7f, expected);
						const Strike strike{ 1.f, 1.f, sprint };
						Near(strike.Scale() * hits, total, "sprint minimum per press, not per hit");
						Near(strike.WaveScale(1.f), total, "same minimum on a single magic wave");
						Cycle heavy{ hits, w.sprint[1] };
						heavy.Sprint(w, true, paired, step);
						Near(heavy.Share() * hits, 1.f, "sprint power independent of first step");
					}
				}
			}
		}
		const auto w = Find("erdlc_lightgreatsword1h");
		Check(w != nullptr, "longsword sprint");
		Cycle sprint{ 2, 1.03333f };
		sprint.Sprint(*w, false, true, kDefaultPairedDamage);
		Near(sprint.Share() * 45.f, 34.24599f, "paired iron longsword at base damage 45");
		Cycle solo{ 2, .73333f };
		solo.Sprint(*w, false, false, 1.f);
		Near(solo.Share() * 2.f, 1.f, "single longsword gets Light1, not Paired1");
	}

	void PowerSprint()
	{
		// Iron greatsword, two contacts in each clip. A short sprint window used
		// to reduce the configured 1.50 to 1.127, below an uncharged Heavy1.
		const auto w = Find("erdlc_lightgreatsword");
		Check(w != nullptr, "two-handed light greatsword");
		Cycle sprint{ 2, 1.102f };
		sprint.Sprint(*w, true, false, 0.f);
		Cycle tap{ 2, 1.0125f };
		tap.Heavy(*w, 1, false, 0.f, 0.f);
		const Strike run{ 1.f, 1.5f, sprint };
		const Strike standing{ 1.f, 1.3f, tap };
		Near(88.4f * run.Scale(1.3f), 51.f, "sprint per hit after replacing the engine multiplier");
		Near(68.f * standing.Scale(), 68.f * 1.3f * 1.0125f / 1.0875f / 2.f, "unchanged standing hit");
		Check(run.Scale() > standing.Scale(), "sprint beats tap at default settings");
		for (unsigned hits = 1; hits <= 4; ++hits) {
			for (float ratio : { .75f, 1.f, 1.2f }) {
				Cycle cycle{ hits, w->sprint[1] * ratio };
				cycle.Sprint(*w, true, false, 0.f);
				const Strike custom{ 1.f, 1.7f, cycle };
				const float total = 1.7f * (hits == 1 ? 1.f : std::max(1.f, ratio));
				Near(custom.Scale() * hits, total, "sprint floor preserves stronger attacks");
				Near(custom.WaveScale(1.f), total, "one wave uses the same sprint total");
			}
		}
	}

	void AllPowerSprints()
	{
		const float presets[][2]{ { 1.f, 1.05f }, { 1.8f, .8f }, { .5f, 2.f }, { 0.f, 0.f } };
		for (const auto& w : references) {
			for (bool dual : { false, true }) {
				const auto times = dual ? w.dualMultiQuick : w.multiQuick;
				for (const auto& weights : presets) {
					float strongest = 0.f;
					for (int i = 0; i < 2; ++i) {
						Cycle tap{ times[i] > 0.f ? 2u : 1u, times[i] };
						tap.Heavy(w, i + 1, dual, 0.f, 0.f);
						const Strike standing{ weights[i], 1.3f, tap };
						strongest = std::max(strongest, standing.Scale() * tap.hits);
					}
					for (unsigned hits = 1; hits <= 4; ++hits) {
						for (float ratio : { .75f, 1.f, 1.4f }) {
							Cycle cycle{ hits, w.sprint[1] * ratio };
							cycle.Sprint(w, true, false, 0.f);
							Strike sprint{ 1.f, 1.5f, cycle };
							const float expected = std::max(strongest, sprint.Scale() * hits);
							sprint.CoverGroundTaps(w, dual, 1.3f, weights);
							Near(sprint.Scale() * hits, expected, w.name);
							Near(sprint.WaveScale(1.f), expected, "power sprint wave floor");
						}
					}
				}
			}
		}
		const auto w = Find("erdlc_lightgreatsword1h");
		Check(w != nullptr, "one-handed longsword");
		Cycle cycle{ 2, 1.16667f };
		cycle.Sprint(*w, true, false, 0.f);
		Strike sprint{ 1.f, 1.5f, cycle };
		sprint.CoverGroundTaps(*w, false, 1.3f, presets[0]);
		Near(sprint.Scale() * 2.f, 1.547f, "longsword sprint matches uncharged second heavy");
	}

	void BoundWeapons()
	{
		// In STB the enchantment creates a separate elemental spell before
		// the carrier's magnitude hook. The child alone must receive the scale.
		for (const float base : { 34.f, 38.f, 60.f, 85.f }) {
			Near(BoundPreview(base, base, 1.3f, 2.5f), base, "idle or filtered perk");
			Near(BoundPreview(base, base * 1.1f, 1.3f, 2.5f), base * 1.1f, "unrelated modifier");
			float prev = 0.f;
			for (int percent = 0; percent <= 100; ++percent) {
				const float target = Power(1.3f, 2.5f, static_cast<float>(percent) / 100.f);
				const float preview = BoundPreview(base, base * 1.3f, 1.3f, target);
				Check(preview > prev, "bound preview follows held charge");
				Near(preview, base * target, "bound preview replaces x1.3");
				for (const float perk : { 1.f, 1.3f }) {
					Near(base * perk * Strike{ 1.f, target, {} }.Scale(perk), preview, "bound first hit matches preview");
					Near(base * perk * Strike{ 1.05f, target, {} }.Scale(perk), preview * 1.05f, "bound second heavy");
				}
				prev = preview;
			}
			Near(base * Strike{ 1.25f, 1.f, {} }.Scale(), base * 1.25f, "bound light combo step six");
		}
	}

	void ChargeSweep(std::string_view set, int step, bool dual, float hold, unsigned quickHits, float quick,
		unsigned fullHits, float full)
	{
		const auto w = Find(set);
		Check(w != nullptr, set);
		float previous = 0.f;
		for (int percent = 0; percent <= 100; ++percent) {
			const auto f = static_cast<float>(percent) / 100.f;
			const bool charged = percent == 100;
			Cycle cycle{ charged ? fullHits : quickHits, charged ? full : quick };
			cycle.Heavy(*w, step, dual, f, hold);
			const Strike strike{ 1.f, Power(1.3f, 2.5f, f), cycle };
			const float total = static_cast<float>(cycle.hits) * strike.Scale();
			Check(std::isfinite(total) && total > previous, set);
			if (percent == 0)
				Near(total, 1.3f * (quickHits == 1 ? 1.f : quick / w->quick[step - 1]), "tap endpoint");
			if (charged)
				Near(total, 2.5f * (fullHits == 1 ? 1.f : (full - hold) / w->charged[step - 1]), "full endpoint");
			previous = total;
		}
	}
}

int main()
{
	PairedSpeed();
	DaggerSpeed();
	TantoSpeed();
	PairedClock("dagger", 1.3f, 1.88067f, 1.1f, 31.f, 33.f);
	PairedClock("sword", 1.f, .93333f, 1.53333f, 20.f, 46.f);
	PairedClock("waraxe", .9f, 1.18222f, 1.18519f, 38.f, 48.f);
	PairedClock("mace", .8f, 1.18222f, 1.33333f, 38.f, 48.f);
	PairedClock("katana", 1.f, 1.30667f, 1.2f, 28.f, 36.f);
	PairedClock("spear", 1.f, 1.07333f, 1.f, 23.f, 30.f);
	PairedClock("curvedsword", 1.f, 1.02667f, 1.4f, 22.f, 42.f);
	PairedClock("erdlc_greatkatana1h", 1.f, 1.43333f, 1.5f, 43.f, 45.f);
	PairedClock("erdlc_lightgreatsword1h", 1.f, 1.f, 1.03333f, 30.f, 31.f);
	const auto tanto = Find("erdlc_backhandblade");
	Check(tanto && tanto->timing.series == 1.f && tanto->timing.sprint == 1.f, "keep authored backhand timing");
	LightSprint();
	PowerSprint();
	AllPowerSprints();
	BoundWeapons();
	Near(ComboStep(1.15f, true, false, kDefaultPairedDamage), 1.38f, "paired fourth step");
	Near(ComboStep(.7f, true, false, kDefaultPairedDamage), .84f, "custom paired weight");
	Near(ComboStep(0.f, true, false, kDefaultPairedDamage), 0.f, "disabled paired step");
	Near(ComboStep(1.1f, false, false, kDefaultPairedDamage), 1.1f, "other series unchanged");
	Near(ComboStep(0.f, true, true, kDefaultPairedDamage), 1.f, "paired sprint is not a step");
	Near(ComboStep(0.f, false, true, kDefaultPairedDamage), 1.f, "solo sprint unchanged");
	const auto sword = Find("sword");
	Check(sword != nullptr, "sword windows");
	Cycle first{ 2, .93333f }, last{ 2, 2.10f };
	first.Light(*sword, false, true, 1.3f);
	last.Light(*sword, true, true, 1.3f);
	Near(Strike{ 1.15f, 1.f, last }.Scale() / first.Share(), 1.15f, "sword #4 vs #1 per blade");
	Near(Strike{ .7f, 1.f, last }.Scale() / first.Share(), .7f, "custom paired step is preserved");
	Near(Cycle{ 1, .50f, .40f }.Share(), 1.f, "ordinary single unchanged");
	Near(Cycle{ 2, .50f, .40f }.Share(), .625f, "two contacts in 0.5 s vs one in 0.4 s");
	Near(Cycle{ 2, .40f, .40f, .8f }.Share(), .625f, "same duration at a slower playback rate");
	Near(Cycle{ 3, .50f, 0.f }.Share(), 1.f / 3.f, "missing reference");
	Near(Cycle{ 4, std::numeric_limits<float>::quiet_NaN(), .40f }.Share(), .25f, "invalid marker");
	Near(Power(1.3f, 2.5f, -.2f), 1.3f, "tap");
	Near(Power(1.3f, 2.5f, .5f), 1.9f, "half charge");
	Near(Power(1.3f, 2.5f, 1.2f), 2.5f, "full charge");
	Near(Power(1.1f, 3.1f, .25f), 1.6f, "user-defined power settings");
	// UGS uses attackPowerStartForward (ATKD 2.3) but has a single jump
	// contact at 0.65 s. Neither a preceding full charge nor a later landing
	// changes the target. During a graph transition the fallback is one hit.
	const Strike previous{ 1.20f, Power(1.3f, 2.5f, 1.f), {} };
	Near(previous.Scale(), 3.f, "charged ground finisher");
	const auto ugs = PowerJump(1.5f, 1, 1);
	Check(ugs.jumpPower && ugs.step == 1.f, "jump is independent of the combo");
	Near(ugs.Scale(), 1.5f, "UGS power jump");
	Near(PowerJump(1.5f, 0, 0).Scale(), 1.5f, "air/landing transition");
	Near(PowerJump(1.65f, 1, 1).Scale(), 1.65f, "independent jump setting");
	for (const float applied : { 1.f, 1.3f, 1.5f, 2.3f, 2.3f * .65f }) {
		Near(ugs.Scale(applied) * applied, 1.5f, "replace built-in jump power exactly once");
		for (unsigned swings : { 1u, 2u }) {
			const auto two = PowerJump(1.5f, 2, swings);
			Near(two.Scale(applied) * applied, .75f, "multi-contact jump");
			Near(two.WaveScale(applied) * applied * static_cast<float>(swings), 1.5f, "jump waves");
		}
	}
	Near(Strike{ 0.f, 2.5f, {} }.Scale(), 0.f, "disabled step");
	for (const auto& w : references) {
		Check(Find(w.name) == &w && w.light > 0.f && w.finish > 0.f, w.name);
		if (w.pairedBase > 0.f) {
			for (unsigned hits = 1; hits <= 4; ++hits) {
				Cycle clip{ hits, 1.f };
				clip.swings = std::min(hits, 2u);
				clip.Light(w, false, true, 1.3f);
				const Strike before{ 1.05f, 1.f, clip };
				const Strike after{ ComboStep(1.05f, true, false, kDefaultPairedDamage), 1.f, clip };
				for (float applied : { 1.f, 1.3f, 1.5f }) {
					Near(after.Scale(applied), before.Scale(applied) * 1.2f, "one bonus per contact");
					Near(after.WaveScale(applied), before.WaveScale(applied) * 1.2f, "one bonus per wave");
				}
			}
		}
		for (int i = 0; i < 2; ++i)
			Check(w.quick[i] > 0.f && w.charged[i] > 0.f && w.sprint[i] > 0.f &&
				w.jump[i] > 0.f && w.landing[i] > 0.f, w.name);
	}
	Check(!Find("fist") && !Find("unknown"), "do not retune other movesets");
	for (const float step : { 1.f, 1.05f, 1.10f, 1.15f, 1.2f, .85f }) {
		for (const float power : { 1.f, 1.3f, 1.5f, 1.9f, 2.5f }) {
			for (unsigned hits = 2; hits <= 4; ++hits) {
				for (unsigned swings = 1; swings <= hits; ++swings) {
					const Strike strike{ step, power, { hits, .5f, .4f, 1.f, swings } };
					// Dual/ordinary, bound weapon, enchantment/blessing and physical perk.
					for (const float base : { 1.f, 1.3f, 1.5f, 2.3f * .65f }) {
						const float dealt = strike.Scale(base) * base;
						const float total = step * power * 1.25f;
						Near(dealt * static_cast<float>(hits) / .5f, step * power / .4f, "equal DPS");
						Near(dealt * static_cast<float>(hits - 1), total - dealt, "one miss");
						Near(strike.WaveScale(base) * base * static_cast<float>(swings), total, "wave budget");
					}
				}
			}
		}
	}
	Pair("sword", { { 1, .56667f }, { 1, .6f }, { 1, .63333f }, { 1, .53333f }, { 1, 1.46667f } },
		{ { 2, .93333f }, { 2, .93333f }, { 2, 1.12f }, { 2, 2.1f } });
	Pair("erdlc_backhandblade", { { 1, .53533f }, { 1, .602f }, { 1, .602f }, { 1, .56867f }, { 1, .56867f }, { 1, 1.23333f } },
		{ { 2, .73533f }, { 2, .702f }, { 2, .802f }, { 1, .702f }, { 2, .902f }, { 2, 1.16667f } });
	Pair("erdlc_lightgreatsword1h", { { 1, .7f }, { 1, .76667f }, { 1, .63333f }, { 1, .7f }, { 2, 1.56667f } },
		{ { 2, 1.f }, { 2, .76667f }, { 3, .93333f }, { 4, 1.56667f } });
	// Quick and full clips may have different contact counts and recovery windows.
	ChargeSweep("dagger", 1, false, .78f, 1, .73667f, 1, 1.64667f);
	ChargeSweep("dagger", 2, false, .693f, 1, .82333f, 1, 1.90667f);
	ChargeSweep("erdlc_lightgreatsword", 1, false, .6375f, 2, 1.0125f, 2, 1.8375f);
	ChargeSweep("erdlc_lightgreatsword", 2, false, .6f, 2, 1.4625f, 2, 2.4375f);
	ChargeSweep("erdlc_lightgreatsword1h", 1, false, .733334f, 2, .83533f, 2, 1.63333f);
	ChargeSweep("erdlc_lightgreatsword1h", 2, false, .7f, 2, 1.13333f, 2, 2.23333f);
	ChargeSweep("erdlc_backhandblade", 1, true, .266666f, 2, .73333f, 2, 1.56458f);
	ChargeSweep("erdlc_backhandblade", 2, true, .433333f, 2, .8f, 3, 2.1375f);
	ChargeSweep("erdlc_backhandblade", 2, false, .433333f, 1, .96667f, 2, 2.1f);
	ChargeSweep("erdlc_backhandblade2h", 1, false, .6375f, 2, .825f, 1, 1.95f);
	ChargeSweep("erdlc_backhandblade2h", 2, false, .525f, 2, .9f, 3, 2.325f);
	ChargeSweep("curvedsword", 1, false, .633f, 1, .63333f, 2, 2.2f);
	ChargeSweep("curvedsword", 2, false, .5f, 1, 1.06667f, 2, 2.46667f);
	std::cout << checks << " damage checks passed\n";
}
