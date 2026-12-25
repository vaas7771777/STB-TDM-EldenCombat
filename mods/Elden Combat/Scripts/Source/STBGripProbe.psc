Scriptname STBGripProbe extends Actor Hidden

Event OnInit()
    Snap()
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

Function Snap() Global
    Actor owner = Game.GetPlayer()
    string pose = "STB grip snapshot " + owner.GetEquippedWeapon(false) + "\n"
    pose += NodePose(owner, "WEAPON")
    pose += NodePose(owner, "IronClaymore:0")
    pose += NodePose(owner, "PreWEAPON")
    pose += NodePose(owner, "NPC R Hand [RHnd]")
    pose += NodePose(owner, "NPC L Hand [LHnd]")
    pose += NodePose(owner, "NPC L Finger10 [LF10]")
    pose += NodePose(owner, "NPC L Finger20 [LF20]")
    pose += NodePose(owner, "NPC L Finger22 [LF22]")
    pose += NodePose(owner, "NPC L Thumb0 [LTh0]")
    pose += NodePose(owner, "NPC L Finger00 [LF00]")
    pose += NodePose(owner, "NPC L Forearm [LLar]")
    pose += NodePose(owner, "NPC L UpperArm [LUar]")
    pose += NodePose(owner, "NPC R UpperArm [RUar]")
    pose += NodePose(owner, "NPC Spine2 [Spn2]")
    if MiscUtil.WriteToFile("STB-GripPose.txt", pose, true, true)
        MiscUtil.PrintConsole("STB grip pose saved.")
    else
        MiscUtil.PrintConsole("STB grip pose write failed.")
    endif
EndFunction