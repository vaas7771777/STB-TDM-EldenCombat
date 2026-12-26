using HKX2E;
using System.Collections;
using System.Reflection;
using Type = System.Type;
using System.Xml.Linq;
using State = HKX2E.hkbStateMachineStateInfo;
using Machine = HKX2E.hkbStateMachine;
using Edge = HKX2E.hkbStateMachineTransitionInfo;

namespace EldenCombat;

// Work on Pandora's live graph. Do not copy packfile IDs, event slots or
// variable indices from a previously generated set of behaviors.
internal sealed class Graph
{
    readonly hkbBehaviorGraphData data;
    readonly hkbBehaviorGraphStringData strings;
    readonly List<IHavokObject> objects;
    readonly Dictionary<string, hkbExpressionCondition> expressions = new();

    public Graph(hkbBehaviorGraph graph)
    {
        data = graph.data ?? throw new InvalidDataException("Missing graph data");
        strings = data.stringData ?? throw new InvalidDataException("Missing graph strings");
        objects = Walk(graph.rootGenerator!).ToList();
    }

    // HKX objects implement structural Equals/GetHashCode and may contain
    // back references. Walk by identity, including objects added by other mods.
    static readonly Dictionary<Type, PropertyInfo[]> children = new();
    public static IEnumerable<IHavokObject> Walk(IHavokObject start)
    {
        HashSet<IHavokObject> seen = new(ReferenceEqualityComparer.Instance);
        var stack = new Stack<IHavokObject>();
        stack.Push(start);
        while (stack.TryPop(out var obj))
        {
            if (!seen.Add(obj)) continue;
            yield return obj;
            Type type = obj.GetType();
            if (!children.TryGetValue(type, out var fields))
                children[type] = fields = type.GetProperties().Where(p =>
                    typeof(IHavokObject).IsAssignableFrom(p.PropertyType) ||
                    (p.PropertyType.IsGenericType && typeof(IEnumerable).IsAssignableFrom(p.PropertyType)
                     && typeof(IHavokObject).IsAssignableFrom(p.PropertyType.GenericTypeArguments[0]))).ToArray();
            foreach (var field in fields)
            {
                var value = field.GetValue(obj);
                if (value is IHavokObject child) stack.Push(child);
                else if (value is IEnumerable list)
                    foreach (var item in list.OfType<IHavokObject>()) stack.Push(item);
            }
        }
    }

    public static T One<T>(IEnumerable<T> candidates, string description)
    {
        var found = candidates.Take(2).ToArray();
        if (found.Length != 1)
            throw new InvalidDataException($"{description}: expected one match, got {(found.Length == 0 ? "none" : "multiple")}");
        return found[0];
    }

    public T Node<T>(string name) where T : hkbNode =>
        One(objects.OfType<T>().Where(n => n.name == name), $"{typeof(T).Name} {name}");

    public static State Find(Machine machine, string name) =>
        One(machine.states.Where(x => x.name == name), $"{machine.name}/{name}");

    public static State Add(Machine machine, string name, int preferred)
    {
        if (machine.states.Any(s => s.name == name))
            throw new InvalidDataException($"Already patched: {name}");
        var used = machine.states.Select(s => s.stateId).ToHashSet();
        while (used.Contains(preferred)) preferred++;
        var state = State.GetDefault();
        state.name = name;
        state.stateId = preferred;
        state.transitions = new();
        machine.states = [.. machine.states, state];
        return state;
    }

    static int Index(IList<string> table, string name)
    {
        int i = table.IndexOf(name);
        return i >= 0 ? i : throw new InvalidDataException($"Missing graph entry: {name}");
    }

    public int Event(string name) => name == "-" ? -1 : Index(strings.eventNames, name);
    public string EventName(int id) => id < 0 ? "-" : strings.eventNames[id];
    public int Variable(string name) => Index(strings.variableNames, name);
    public void AddEvent(string name)
    {
        if (strings.eventNames.Contains(name)) return;
        if (strings.eventNames.Count != data.eventInfos.Count)
            throw new InvalidDataException("Event table length mismatch");
        strings.eventNames = [.. strings.eventNames, name];
        data.eventInfos = [.. data.eventInfos, new hkbEventInfo()];
    }

    public int AddVariable(string name, VariableType type)
    {
        var initial = data.variableInitialValues!;
        int i = strings.variableNames.Count;
        if (strings.variableNames.Contains(name) || data.variableInfos.Count != i || initial.wordVariableValues.Count != i)
            throw new InvalidDataException($"Variable table mismatch or duplicate: {name}");
        strings.variableNames = [.. strings.variableNames, name];
        data.variableInfos = [.. data.variableInfos, new hkbVariableInfo { type = (sbyte)type }];
        initial.wordVariableValues = [.. initial.wordVariableValues, new hkbVariableValue()];
        return i;
    }

    public static hkbVariableBindingSet Binding(string member, int variable) => new()
    {
        indexOfBindingToEnable = -1,
        bindings = [new hkbVariableBindingSetBinding { memberPath = member, variableIndex = variable, bitIndex = -1 }]
    };

    public hkbExpressionCondition Condition(string expression)
    {
        if (!expressions.TryGetValue(expression, out var condition))
            expressions.Add(expression, condition = new() { expression = expression });
        return condition;
    }

    public static hkbBlendingTransitionEffect Blend(string name, float seconds) => new()
    {
        name = name, duration = seconds, eventMode = (sbyte)EventMode.EVENT_MODE_IGNORE_FROM_GENERATOR,
        selfTransitionMode = (sbyte)SelfTransitionMode.SELF_TRANSITION_MODE_CONTINUE_IF_CYCLIC_BLEND_IF_ACYCLIC,
        blendCurve = (sbyte)BlendCurve.BLEND_CURVE_SMOOTH
    };

    public void ApplyTransitions()
    {
        var blend = Blend("STB_EldenAttackFromDodgeBlend", .25f);
        blend.flags = (ushort)FlagBits.FLAG_IGNORE_FROM_WORLD_FROM_MODEL;
        objects.Add(blend);
        using var resource = typeof(Graph).Assembly.GetManifestResourceStream("Transitions.xml")!;
        var attack = Node<Machine>("1HM_AttackBehavior");
        foreach (var spec in XElement.Load(resource).Elements("state"))
        {
            var machine = Node<Machine>(spec.Attribute("machine")!.Value);
            var state = Find(machine, spec.Attribute("name")!.Value);
            var table = state.transitions ?? throw new InvalidDataException("Missing transitions: " + state.name);
            var original = table.transitions.ToList();
            var replacements = new Dictionary<int, List<Edge>>();
            var additions = new List<Edge>();
            foreach (var group in spec.Elements().GroupBy(x => x.Attribute("event")!.Value))
            {
                var change = group.Where(x => x.Name == "add").Select(x => Parse(x, machine, attack)).ToList();
                var expected = group.Where(x => x.Name == "match").Select(x => Parse(x, machine, attack)).ToList();
                int first = -1;
                foreach (var edge in expected)
                {
                    var indices = Enumerable.Range(0, original.Count).Where(i =>
                        !replacements.ContainsKey(i) && Matches(original[i], edge));
                    int index = One(indices, $"{state.name} -> {group.Key}. Check STB Anim and patch order");
                    replacements[index] = [];
                    if (first < 0) first = index;
                }
                if (first >= 0) replacements[first] = change;
                else
                {
                    if (original.Any(e => e.eventId == Event(group.Key)))
                        throw new InvalidDataException($"Unexpected existing route: {state.name} -> {group.Key}");
                    additions.AddRange(change);
                }
            }
            // Keep unrelated transitions (including new rolls and alternate
            // sprint states from STB Anim) in their incoming priority order.
            List<Edge> result = [];
            for (int i = 0; i < original.Count; ++i)
                if (replacements.TryGetValue(i, out var change)) result.AddRange(change);
                else result.Add(original[i]);
            table.transitions = [.. result, .. additions];
        }
    }

    static bool Matches(Edge a, Edge b) =>
        a.eventId == b.eventId && a.toStateId == b.toStateId && a.flags == b.flags &&
        a.fromNestedStateId == b.fromNestedStateId && a.toNestedStateId == b.toNestedStateId &&
        a.priority == b.priority && a.transition == b.transition &&
        (a.condition == null || a.condition is hkbExpressionCondition) &&
        (a.condition as hkbExpressionCondition)?.expression == (b.condition as hkbExpressionCondition)?.expression &&
        a.triggerInterval.Equals(b.triggerInterval) && a.initiateInterval.Equals(b.initiateInterval);

    Edge Parse(XElement rule, Machine machine, Machine attack)
    {
        string? Attr(string key) => (string?)rule.Attribute(key);
        hkbStateMachineTimeInterval Interval(string name)
        {
            var span = (Attr(name) ?? "- -").Split(' ');
            return new() { enterEventId = Event(span[0]), exitEventId = Event(span[1]) };
        }
        var effect = Attr("blend");
        var duration = (float?)rule.Attribute("duration");
        var row = Edge.GetDefault();
        row.eventId = Event(Attr("event")!);
        row.toStateId = Find(machine, Attr("to")!).stateId;
        if (Attr("nested") is string target) row.toNestedStateId = Find(attack, target).stateId;
        row.transition = One(objects.OfType<hkbBlendingTransitionEffect>().Where(e =>
            e.name == effect && (duration == null || Math.Abs(e.duration - duration.Value) < 0.00001f)), "Blend " + effect);
        if (Attr("when") is string expression) row.condition = Condition(expression);
        row.triggerInterval = Interval("triggerInterval");
        row.initiateInterval = Interval("initiateInterval");
        row.flags = 0;
        if (Attr("flags") is string flags)
            foreach (var flag in flags.Split('|'))
                row.flags |= (short)Enum.Parse<TransitionFlags>("FLAG_" + flag);
        return row;
    }
}
