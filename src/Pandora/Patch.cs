using HKX2E;
using Pandora.API.Patch;
using Pandora.API.Patch.Skyrim64;
using Pandora.API.Patch.Skyrim64.AnimData;
using Pandora.Skyrim.AnimData;
using System.Globalization;
using Edge = HKX2E.hkbStateMachineTransitionInfo;
using Machine = HKX2E.hkbStateMachine;
using State = HKX2E.hkbStateMachineStateInfo;
using Clip = HKX2E.hkbClipGenerator;
using static EldenCombat.Graph;

namespace EldenCombat;

public sealed class Patch : ISkyrim64Patch
{
    public RuntimeMode Mode => RuntimeMode.Serial;
    public RunOrder Order => RunOrder.PostLaunch;

    public void Run(IProjectManager manager)
    {
        string log = Path.Combine(manager.GetOutputDirectory().FullName, "STB-EldenCombat-Pandora.log");
        File.WriteAllText(log, "Pending. Do not use partial output.\n");
        try
        {
            // The male and female projects share the third-person graphs.
            // Their animation and motion tables remain separate.
            var projects = new[] { "defaultmale", "defaultfemale" }.Select(name =>
                manager.TryGetProject(name, out var project) ? project :
                    throw new InvalidDataException("Missing project: " + name)).ToArray();
            Graph Load(string name)
            {
                var pack = One(manager.ActivePackFiles.Where(f =>
                    f.Name.Equals(name, StringComparison.OrdinalIgnoreCase) &&
                    projects.Contains(f.ParentProject)), "Active human graph " + name);
                var graph = One(pack.Container.namedVariants.Select(v => v?.variant).OfType<hkbBehaviorGraph>(), name);
                return new Graph(graph);
            }

            var master = Load("0_master");
            var weapon = Load("1hm_behavior");
            foreach (var suffix in new[] { "Fwd", "Bwd", "Lft", "Rt", "InPlace" })
            {
                master.AddEvent("TSW_HeavyQuick" + suffix);
                weapon.AddEvent("TSW_HeavyQuick" + suffix);
            }
            var animations = Jump(master);
            var sprint = Sprint(weapon);
            Power(weapon);
            Alternating(weapon);
            Pitch(weapon);
            weapon.AddVariable("STB_EldenPlayerEntry", VariableType.VARIABLE_TYPE_BOOL);
            weapon.ApplyTransitions();
            foreach (var project in projects)
            {
                if (!manager.ActivePackFiles.Contains(project.CharacterPackFile))
                    throw new InvalidDataException($"Missing active character: {project.Identifier}");
                foreach (var animation in animations)
                    project.CharacterPackFile.AddUniqueAnimation(animation);
                AddSprintMotion(project.AnimData ?? throw new InvalidDataException(project.Identifier), sprint);
            }
            File.WriteAllText(log, "OK STB Elden Combat. Patched 0_master, 1hm_behavior, defaultmale and defaultfemale before export.\n");
        }
        catch (Exception ex)
        {
            File.WriteAllText(log, $"FAILED. Do not use this output.\n{ex}\n");
            throw;
        }
    }

    static List<string> Jump(Graph g)
    {
        var root = g.Node<Machine>("RootBehaviorGraph");
        var fall = Find(root, "JumpFallState");
        var land = Find(root, "JumpLandState");
        var ground = Find(root, "Default_State");
        var jumpModifier = g.Node<BSIsActiveModifier>("Jump_BSIsActiveModifier");
        var wildcard = root.wildcardTransitions!;
        g.AddVariable("STB_EldenJumpActive", VariableType.VARIABLE_TYPE_BOOL);
        g.AddEvent("TSW_JumpAttackEnd");
        string[] guarded = ["JumpFall", "JumpFallDirectional", "JumpLand", "JumpLandDirectional",
                            "JumpLandEnd", "JumpStandingStart", "JumpDirectionalStart"];
        var seen = new HashSet<string>();
        foreach (var row in wildcard.transitions)
        {
            var name = g.EventName(row.eventId);
            if (!guarded.Contains(name)) continue;
            seen.Add(name);
            const string guard = "STB_EldenJumpActive == 0";
            const short disabled = (short)TransitionFlags.FLAG_DISABLE_CONDITION;
            if (row.condition == null || (row.flags & disabled) != 0)
                row.condition = g.Condition(guard);
            else if (row.condition is hkbExpressionCondition old)
                row.condition = g.Condition($"({old.expression}) && ({guard})");
            else throw new InvalidDataException($"Unsupported jump condition: {name}");
            row.flags &= ~disabled;
        }
        if (!seen.SetEquals(guarded)) throw new InvalidDataException("Missing jump routes");
        var enterAir = Blend("TSW_JumpAttackIn", .10f);
        var exitAir = Blend("TSW_JumpAttackOut", .25f);
        var exitLand = Blend("STB_JumpAttackLandOut", 1f / 6f);
        var notify = new hkbStateMachineEventPropertyArray
        {
            events = [new() { id = g.Event("JumpLandEnd") }, new() { id = g.Event("EnableBumper") }]
        };
        List<string> animations = [];
        Clip NewClip(string name, string file)
        {
            var clip = Clip.GetDefault();
            clip.name = name + "_Clip";
            clip.animationName = @"Animations\TSW\" + file + ".hkx";
            animations.Add(clip.animationName);
            return clip;
        }
        Edge Link(string name, State target, hkbBlendingTransitionEffect transition)
        {
            var row = Edge.GetDefault();
            row.eventId = g.Event(name);
            row.toStateId = target.stateId;
            row.transition = transition;
            return row;
        }
        foreach (string kind in new[] { "Light", "Heavy" })
        {
            bool heavy = kind == "Heavy";
            var air = Add(root, "TSW_JumpAttack" + kind, heavy ? 201 : 200);
            g.AddEvent(air.name);
            air.enterNotifyEvents = fall.enterNotifyEvents;
            air.generator = new hkbModifierGenerator
            {
                name = air.name + "_MG", modifier = jumpModifier, generator = NewClip(air.name, "JumpAttack" + kind)
            };
            var start = Link(air.name, air, enterAir);
            start.flags |= (short)TransitionFlags.FLAG_IS_LOCAL_WILDCARD;
            wildcard.transitions = [.. wildcard.transitions, start];
            var exits = new List<Edge> { Link("TSW_JumpAttackEnd", fall, exitAir) };
            foreach (bool fast in new[] { false, true })
            {
                var state = Add(root, "STB_JumpAttackLand" + kind + (fast ? "Short" : ""),
                                (heavy ? 222 : 220) + (fast ? 1 : 0));
                g.AddEvent(state.name);
                state.enterNotifyEvents = land.enterNotifyEvents;
                state.exitNotifyEvents = notify;
                state.generator = NewClip(state.name, state.name);
                state.transitions!.transitions = [Link("TSW_JumpAttackEnd", ground, exitLand)];
                string blend = !fast && !heavy ? "STB_JumpAttackLandIn" : state.name + "In";
                exits.Add(Link(state.name, state, Blend(blend, ((heavy ? 7 : 6) - (fast ? 2 : 0)) / 30f)));
            }
            air.transitions!.transitions = exits;
        }
        return animations;
    }

    // Create a distinct playback instance while retaining the current setup's
    // trigger array, speed binding, crop flags and annotations.
    static Clip Duplicate(Clip clip, string name) => new()
    {
        name = name, triggers = clip.triggers, animationName = clip.animationName,
        variableBindingSet = clip.variableBindingSet, userData = clip.userData,
        cropStartAmountLocalTime = clip.cropStartAmountLocalTime, cropEndAmountLocalTime = clip.cropEndAmountLocalTime,
        startTime = clip.startTime, playbackSpeed = clip.playbackSpeed, enforcedDuration = clip.enforcedDuration,
        userControlledTimeFraction = clip.userControlledTimeFraction, animationBindingIndex = clip.animationBindingIndex,
        mode = clip.mode, flags = clip.flags
    };

    static void Alternating(Graph g)
    {
        var machine = g.Node<Machine>("1HM_AttackBehavior");
        void Alternate(string source, string name, int preferred, string modifier, string clipName)
        {
            var a = Find(machine, source);
            var b = Add(machine, name, preferred);
            var clip = g.Node<Clip>(clipName);
            var mod = One(Walk(machine).OfType<hkbModifier>().Where(x => x.name == modifier), modifier);
            b.exitNotifyEvents = a.exitNotifyEvents;
            b.generator = new BSiStateTaggingGenerator
            {
                name = name + "_iStateGen", iStateToSetAs = 12, iPriority = 8, userData = 1,
                pDefaultGenerator = new hkbModifierGenerator
                {
                    name = name + "_MG", userData = 1, modifier = mod, generator = Duplicate(clip, clipName)
                }
            };
        }
        // STB Anim uses 60 for AttackForwardSprint_B. Allocate all B states
        // inside their owner machine, and resolve the links by state name.
        Alternate("LeftHandAttack_State", "TSW_LeftHandAttackB", 64, "AttackLeftHandModifierList", "DW_AttackRight");
        Alternate("DualWield_Attack", "TSW_DualWieldAttackB", 61, "bAllowRotationIsActiveModifier", "DW1HM1HM_PowerAttack");
        Alternate("AttackRight_State", "TSW_H2HAttackRightB", 62, "AttackRightModifierList", "H2H_RightHook");
        Alternate("AttackLeft_State", "TSW_H2HAttackLeftB", 63, "AttackLeftModifierList", "H2H_LeftHook");
    }

    static void Power(Graph g)
    {
        int player = g.Variable("iIsPlayer");
        foreach (string name in new[] { "1HM_AttackPower", "2HM_AttackPower", "2HW_AttackPower", "1HM_AttackPowerFwd" })
        {
            var machine = g.Node<Machine>(name + "_Behavior");
            bool forward = name.EndsWith("Fwd", StringComparison.Ordinal);
            var current = Find(machine, forward ? name + "_Outro" : name);
            if (current.stateId != 1 || current.generator is not Clip clip)
                throw new InvalidDataException("Unexpected power selector: " + name);
            var npc = Add(machine, current.name + "_NPC", machine.states.Count);
            npc.enterNotifyEvents = current.enterNotifyEvents;
            npc.exitNotifyEvents = current.exitNotifyEvents;
            npc.generator = Duplicate(clip, clip.name);
            npc.transitions = current.transitions;
            if (name != "1HM_AttackPower")
            {
                // STB starts 2HM/2HW directly on state 1 and 1HM forward on
                // the intro. The binding selects intro (NPC) or full clip (player).
                if (machine.variableBindingSet != null || machine.startStateId is not (0 or 1))
                    throw new InvalidDataException("Unexpected start binding: " + name);
                machine.variableBindingSet = Binding("startStateId", player);
            }
            if (forward)
            {
                var intro = Find(machine, name + "_Intro").generator as Clip ?? throw new InvalidDataException(name);
                var full = Duplicate(intro, name + "Uncropped");
                full.cropEndAmountLocalTime = full.cropStartAmountLocalTime = full.startTime = 0;
                current.generator = full;
                continue;
            }
            var entry = Find(machine, name + "_Intro");
            var edge = One(entry.transitions!.transitions.Where(x => x.eventId == g.Event("00NextClip") &&
                x.toStateId == current.stateId), name + " intro");
            edge.toStateId = npc.stateId;
            if (name == "1HM_AttackPower")
            {
                var exit = Edge.GetDefault();
                exit.eventId = g.Event("00NextClip");
                exit.toStateId = Find(machine, name + "_Outro").stateId;
                npc.transitions = new() { transitions = [exit] };
            }
        }
    }

    static HashSet<string> Sprint(Graph g)
    {
        var names = new HashSet<string>();
        int player = g.Variable("iIsPlayer");
        hkbGenerator Select(hkbGenerator original, string clipName)
        {
            var clip = One(Walk(original).OfType<Clip>().Where(c => c.name == clipName && c.startTime == 0), clipName);
            names.Add(clip.name);
            // Some STB sprint clips inherit speed from a parent blender.
            // The new player branch bypasses it and must bind its own hand.
            var playerClip = Duplicate(clip, "TSW_" + clip.name);
            var speed = clipName.Contains("LeftHand") ? "leftWeaponSpeedMult" : "weaponSpeedMult";
            playerClip.variableBindingSet = Binding("playbackSpeed", g.Variable(speed));
            return new hkbManualSelectorGenerator
            {
                name = $"TSW_{original.name}_PlayerOrNPC",
                variableBindingSet = Binding("selectedGeneratorIndex", player),
                generators = [original, playerClip]
            };
        }
        foreach (var suffix in new[] { "", "_B" })
        {
            var msg = g.Node<hkbManualSelectorGenerator>("AttackForwardSprintMSG" + suffix);
            var replacements = new Dictionary<hkbGenerator, hkbGenerator>(ReferenceEqualityComparer.Instance);
            foreach (var prefix in new[] { "1HM", "2HM", "2HW" })
            {
                string key = "STB_SprintAttack" + (prefix == "1HM" ? "" : prefix) + "_Blend" + suffix;
                var old = One(msg.generators.Distinct<hkbGenerator>(ReferenceEqualityComparer.Instance)
                    .Where(x => x.name == key), key);
                replacements.Add(old, Select(old, prefix + "_AttackForwardSprint"));
            }
            msg.generators = msg.generators.Select(x => replacements.GetValueOrDefault(x, x)).ToList();
        }
        foreach (var (parent, clip) in new[] {
            ("LeftHandAttackLeftForwardSprint", "1HMLeftHand_AttackForwardSprint"),
            ("AttackPowerForwardSprint", "AttackPowerForwardSprint"),
            ("LeftHandAttackPowerLeftForwardSprint", "1HMLeftHand_AttackPowerForwardSprint"),
            ("AttackPower2HMForwardSprint", "2HM_AttackPowerForwardSprint"),
            ("AttackPower2HWForwardSprint", "2HW_AttackPowerForwardSprint") })
        {
            var mg = g.Node<hkbModifierGenerator>(parent + "_MG");
            mg.generator = Select(mg.generator!, clip);
        }
        if (names.Count != 8) throw new InvalidDataException("Incomplete sprint clips");
        return names;
    }

    // Alias the current project's own motion IDs and trigger lists. Dummy
    // records would make the EC sprint clips lose their root motion.
    static void AddSprintMotion(IProjectAnimData data, HashSet<string> names)
    {
        var lines = data.ToString().Replace("\r", "").Split('\n');
        foreach (var name in names.Order(StringComparer.Ordinal))
        {
            int i = Array.IndexOf(lines, name);
            if (i < 0 || lines.Contains("TSW_" + name))
                throw new InvalidDataException("Missing or repeated sprint motion: " + name);
            float Number(int offset) => float.Parse(lines[i + offset], CultureInfo.InvariantCulture);
            int count = int.Parse(lines[i + 5], CultureInfo.InvariantCulture);
            data.AddClipData(new ClipDataBlock("TSW_" + name, lines[i + 1], Number(2), Number(3), Number(4),
                count, lines[(i + 6)..(i + 6 + count)]));
        }
    }

    static void Pitch(Graph g)
    {
        int pitch = g.AddVariable("STBTwoHandArmPitch", VariableType.VARIABLE_TYPE_REAL);
        foreach (string name in new[] { "ProperCastDirection_EEM", "Aiming_EEM" })
        {
            var expr = g.Node<hkbEvaluateExpressionModifier>(name).expressions!;
            expr.expressionsData = [.. expr.expressionsData, new hkbExpressionData
            {
                expression = "STBTwoHandArmPitch = Pitch * (iRightHandType != 5) * (iRightHandType != 6)",
                assignmentVariableIndex = -1, assignmentEventIndex = -1
            }];
        }
        foreach (string name in new[] { "ProperCastDirectionLeftArm", "ProperCastDirectionRightArm",
                                        "AimingBowAttackLeftArm", "AimingRightArm" })
        {
            var node = g.Node<hkbTwistModifier>(name + "TwistModifier");
            var original = node.variableBindingSet!;
            var angle = One(original.bindings.Where(b => b.memberPath == "twistAngle" &&
                b.variableIndex == g.Variable("Pitch")), name + " pitch");
            // The neck and spine can share this binding. Leave them alone.
            node.variableBindingSet = new hkbVariableBindingSet
            {
                indexOfBindingToEnable = original.indexOfBindingToEnable,
                bindings = original.bindings.Select(b => b != angle ? b : new hkbVariableBindingSetBinding
                {
                    bitIndex = b.bitIndex, memberPath = b.memberPath, bindingType = b.bindingType, variableIndex = pitch
                }).ToList()
            };
        }
    }
}
