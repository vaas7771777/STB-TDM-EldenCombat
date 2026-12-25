Scriptname STBPitchProbe extends Actor Hidden

Event OnInit()
    Actor p = Game.GetPlayer()
    if RegisterForAnimationEvent(p, "weaponSwing")
        MiscUtil.PrintConsole("STB pitch probe ready: perform two single attacks at different view angles.")
        RegisterForSingleUpdate(90.0)
    else
        MiscUtil.PrintConsole("STB pitch probe: could not register weaponSwing.")
    endif
EndEvent

int samples = 0

Event OnAnimationEvent(ObjectReference source, string eventName)
    if source != Game.GetPlayer() || eventName != "weaponSwing" || samples >= 2
        return
    endif
    samples += 1
    int sample = samples
    Actor p = Game.GetPlayer()
    string pose = "STB pitch swing " + sample + " time " + Utility.GetCurrentRealTime() + " weapon " + p.GetEquippedWeapon(false) + "\n"
    pose += "actorX " + p.GetAngleX() + " type " + p.GetAnimationVariableInt("iRightHandType") + " pitch " + p.GetAnimationVariableFloat("Pitch") + " armPitch " + p.GetAnimationVariableFloat("STBTwoHandArmPitch") + " pitchOffset " + p.GetAnimationVariableFloat("PitchOffset") + " TDM " + p.GetAnimationVariableFloat("TDM_Pitch") + "\n"
    pose += NodePose(p, "NPC Root [Root]")
    pose += NodePose(p, "NPC Spine [Spn0]")
    pose += NodePose(p, "NPC Spine1 [Spn1]")
    pose += NodePose(p, "NPC Spine2 [Spn2]")
    pose += NodePose(p, "NPC R Clavicle [RClv]")
    pose += NodePose(p, "NPC R UpperArm [RUar]")
    pose += NodePose(p, "NPC R Forearm [RLar]")
    pose += NodePose(p, "NPC R Hand [RHnd]")
    pose += NodePose(p, "WEAPON")
    pose += NodePose(p, "NPC L Clavicle [LClv]")
    pose += NodePose(p, "NPC L UpperArm [LUar]")
    pose += NodePose(p, "NPC L Forearm [LLar]")
    pose += NodePose(p, "NPC L Hand [LHnd]")
    pose += NodePose(p, "NPC L Finger20 [LF20]")
    pose += NodePose(p, "NPC L Finger22 [LF22]")
    if MiscUtil.WriteToFile("STB-PitchProbe.txt", pose, true, true)
        MiscUtil.PrintConsole("STB pitch swing recorded: " + sample)
    else
        MiscUtil.PrintConsole("STB pitch probe: writing failed.")
    endif
    if sample == 2
        UnregisterForAnimationEvent(p, "weaponSwing")
        UnregisterForUpdate()
    endif
EndEvent

Event OnUpdate()
    UnregisterForAnimationEvent(Game.GetPlayer(), "weaponSwing")
EndEvent
string Function NodePose(Actor owner, string node) Global
    float[] pos = new float[3]
    float[] rot = new float[9]
    if !NetImmerse.GetNodeWorldPosition(owner, node, pos, false)
        return node + " missing\n"
    endif
    string line = node + " xyz " + pos[0] + " " + pos[1] + " " + pos[2]
    if NetImmerse.GetNodeWorldRotationMatrix(owner, node, rot, false)
        int i = 0
        while i < 9
            line += " " + rot[i]
            i += 1
        endwhile
    endif
    return line + "\n"
EndFunction

