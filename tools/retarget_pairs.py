"""Rebuild STB player dual axes, maces and the two-club test override.
Run with Blender Python from the STB workspace. Inputs are the local c0000,
Tarnished export, STB skeleton/meshes and the shared EC conversion tools.
"""
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
import json
from pathlib import Path
import struct

import numpy as np
import universal_retarget_stb as z
from retarget_reference import baked
from hkx_reader import Clip
from retarget_scan import rows
import elden_retarget_all as a
import bevy_retarget_library as b
import elden_dlc_sets as dlc
import build_stb_bevy_jump as jump

er, u, ec = z.ER, z.u, dlc.ec
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT/'build/paired-heavy'
MOD = ROOT/'mods/Elden Combat'
OAR = Path('meshes/actors/character/animations/OpenAnimationReplacer/STB Elden Combat')
INI = Path('SKSE/Plugins/STB_EldenMovesets.ini')
CW = 'DW1HM1HM_PowerAttack.hkx'
RUN = '1HMLeftHand_AttackForwardSprint.hkx'
CLUBS = ('16DDB', '16DDF', '17765', '19945')
SETS = {'Waraxe': (2, 12), 'Mace': (18, 18), 'Club': (2, 2)}
JUMPS = ('JumpAttackLight', 'STB_JumpAttackLandLight', 'STB_JumpAttackLandLightShort')
ACTIONS = ['PairedLight1','PairedLight2','PairedLight3','PairedRun','PairedJump','PairedJumpLand','PairedJumpLandShort']


def original_alias(number):
    # TAE type 1 contains a pointer and then the full source ID. The legacy
    # Tarnished reader interprets the pointer itself as an animation ID.
    raw = er.SRC.tae_raw['a40']
    def read(fmt, off):
        return struct.unpack_from('<'+fmt, raw, off)
    for i in range(read('i', 84)[0]):
        key, off = read('qq', read('q',88)[0]+16*i)
        if key == number:
            kind, body = read('qq',read('q',off+24)[0])
            assert kind == 1
            return read('i',body+8)[0]
    raise KeyError(number)


def source(cat, action):
    index = SETS[cat][action=='PairedRun']
    if action=='PairedJump':
        name = er.air_paired(index)['source']
    else:
        name = er.action(index, action, False)['source']
    file, num = name.split('_')
    if cat == 'Waraxe' and action!='PairedRun':
        assert original_alias(int(num)) == 25000000 + int(num), name
    return name, er.SRC.hkx_name('a'+str(int(file[1:])), int(num))


@lru_cache(None)
def geometry(cat):
    if cat != 'Club':
        return a.envelope(cat)
    # A single shaft with a broader head encloses all three club meshes.
    return (((0,-11,0),(0,23,0),3.7), ((-1,21,0),(-1,40,0),5.), ((0,39,0),(0,46,0),2.7))


@lru_cache(None)
def bevy():
    return baked(Path(er.SANDBOX)/'assets/player_anims.bin')


def fit(cat, action):
    key, src = source(cat,action)
    names, data = bevy()
    ref = data[key][1]
    gp, _ = er.er_globals(src,len(ref))
    error = np.max(abs(ref - gp[:,[er.E_IDX[j] for j in names]]))
    assert error < .0001, (key,error)
    n = len(ref)*2-1
    old = er.FPS
    try:
        er.FPS = 60
        pos, raw = er.retarget(src,n,er.left_blade_fix(u.legacy.cal)[0])
    finally:
        er.FPS = old
    # Preserve the closed hands from a dual weapon clip. The third person
    # graph replaces Shield with the vanilla DW_ShieldAdjustment track.
    base = rows(Clip((MOD/OAR/'Mace Paired1'/CW).read_bytes()))
    raw[:,u.FINGERS] = base[0,u.FINGERS,4:8]
    pos[:,a.SHIELD],raw[:,a.SHIELD] = a.shield_transform('Mace','Mace')
    raw[:,z.PLACEMENT] = u.legacy.soften_fast_rotations(raw[:,z.PLACEMENT].copy())
    p, q = er.fk(er.S_PARENTS,pos,raw)
    raw = z.skyrim_shoulders(raw)
    seg = geometry(cat)
    grip = u.Grip((-20,20),seg,None,seg,weapon_limb_checks=True)
    solver = z.CoupledSolver(pos,raw,raw.copy(),grip,np.zeros(n),np.zeros((n,3)),
                             z.body_envelope(),clavicle_prior=0.)
    solver.prepare_shoulders()
    solver.direction_weight = np.ones((n,3))*2
    solver.release = None
    solver.weapon_pos, solver.weapon_rot = p[:,u.WEAPON], q[:,u.WEAPON]
    solver.offhand_pos, solver.offhand_rot = p[:,a.SHIELD], q[:,a.SHIELD]
    solver.elbow_pos = p[:,[u.ARMS[s][2] for s in 'LR']]
    solver.pose_smooth_sigma = 2.
    solver.body_margin[:] = .6
    solver.limb_margin[:] = .55
    delta = np.zeros((n,len(solver.joints),3))
    for iteration in [9,14]:
        delta = solver.solve(initial=delta,iterations=0,smooth_iterations=iteration)
        rot = solver.rotations(delta)
        z.continuous_twists(rot)
        rot = u.stable_signs(u.unit(rot))
        tests = [solver.measure_pose(rot),solver.intermediate_audit(rot)]
        if all(u.quality_ok(m) for m in tests):
            break
        solver.midpoint_checks = True
    stats = z.shoulder_report(pos,rot)
    print(cat,action,src,'Bevy',error,'shoulders',stats,'checks', [a.score(m) for m in tests],flush=True)
    np.savez(OUT/f'{cat}-{action}.npz',pos=pos,rot=rot)
    return tests

# Normalize the duration per weighted step against the shipping four-step
# cycle. AttackWindows.inc uses the same five decimal places. Clubs share
# the mace clock and damage reference, even though the strike spacing differs.
CYCLE = {'Waraxe':3.78325, 'Mace':3.76047, 'Club':3.76047}
STAGE = OUT/'stage'


def load_fit(cat, action):
    with np.load(OUT/f'{cat}-{action}.npz') as data:
        return data['pos'], data['rot']


def folder(cat, suffix):
    dest = STAGE/OAR/(cat+' '+suffix)
    dest.mkdir(parents=True,exist_ok=True)
    if cat == 'Club':
        conf = json.loads((MOD/OAR/('Mace '+suffix)/'config.json').read_text(encoding='utf-8-sig'))
        conf['name'] = 'Club '+suffix+' (player)'
        conf['description'] = 'Парные двуручники для двух одноручных дубин STB.'
        # Keep the step-specific priority above the fallback for step one.
        conf['priority'] += 300000
        for left in [False, True]:
            forms = [dict(condition='IsEquipped',requiredVersion='1.0.0.0',
                          Form=dict(pluginName='STB.esp',formID=fid),**{'Left hand':left}) for fid in CLUBS]
            conf['conditions'].append(dict(condition='OR',requiredVersion='1.0.0.0',Conditions=forms))
        (dest/'config.json').write_text(json.dumps(conf,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return dest


def fit_short_weapon(cat, name, data, step=None):
    """Final pass on the serialized keys, after retiming and jump stitching."""
    from hkx_audit import classify, timeline
    import short_weapon_fit as short
    clip = Clip(data)
    kind = classify(Path(name))
    phase = 'run' if name == RUN else 'full' if kind == 'landing' else kind
    errors, warnings, hits = timeline(clip, kind)
    if errors or warnings or (phase == 'short') != (not hits):
        raise ValueError((name, errors, warnings, hits))
    x = rows(clip)
    x[:, a.SHIELD, :3], x[:, a.SHIELD, 4:8] = a.shield_transform(cat, cat)
    q = short.fit(cat, x[:, :, :3], x[:, :, 4:8], hits, clip.dt, geometry(cat), phase)
    tracks = short.JOINTS + z.TWIST + [u.WEAPON]
    if (cat == 'Waraxe' and phase == 'run') or short.smooth_return(cat, phase, x[:, :, :3], x[:, :, 4:8]):
        tracks += z.CHEST + z.CLAVICLES
    out = bytearray(data)
    pose = np.frombuffer(Clip(out).pose, '<f4').reshape(clip.frames, clip.tracks, 12)
    pose[:, tracks, 4:8] = q[:, tracks]
    if step is not None:
        # Match the in-game precision before refining the actual combo step.
        rot = pose[:, :, 4:8].astype(float)
        rot[:, a.SHIELD] = x[:, a.SHIELD, 4:8]
        fitted = short.refine_combo(cat, step, x[:, :, :3], rot, hits, clip.dt, geometry(cat))
        changed = short.JOINTS[:3] + z.TWIST[:4] if cat == 'Mace' and step == 3 else tracks
        pose[:, changed, 4:8] = fitted[:, changed]
    action = 'run' if phase == 'run' else step
    if cat in ('Mace', 'Waraxe') and action in (1, 2, 3, 'run'):
        import paired_anatomy
        rot = pose[:, :, 4:8].astype(float)
        rot[:, a.SHIELD] = x[:, a.SHIELD, 4:8]
        fitted = paired_anatomy.apply(cat, action, x[:, :, :3], rot, hits, clip.dt, geometry(cat))
        changed = short.JOINTS + z.TWIST + z.CHEST + [35, 36]
        pose[:, changed, 4:8] = fitted[:, changed]
    result = rows(Clip(out))
    result[:, a.SHIELD] = x[:, a.SHIELD]
    pos, rot = result[:, :, :3], result[:, :, 4:8]
    z.check_shoulders(pos, rot)
    low = inspect_pose(cat, pos, rot, 8)[1].min(0)
    if not np.all(low[:4] >= -.15) or Clip(out).events != clip.events:
        raise ValueError((cat, name, low))
    print('Short weapon', cat, name, low.round(3), flush=True)
    return out


def emit(path,pos,rot,duration,events):
    from hkx_audit import classify,timeline
    cat=path.relative_to(STAGE/OAR).parts[0].split()[0]
    pos,rot=refine(cat,pos,rot)
    if cat=='Waraxe' and path.name==RUN:
        # Project from the serialized pose at each stage. The swept solve
        # uses numerical derivatives and depends on output precision.
        for adjust in (lambda p,q: swept_fix(cat,p,q), axe_followthrough):
            b.write_hkx(path,pos,u.stable_signs(u.unit(rot)),duration,sorted(events))
            x=rows(Clip(path.read_bytes()))
            pos,rot=x[:,:,:3],x[:,:,4:8]
            rot=adjust(pos,rot)
    low=inspect_pose(cat,pos,rot,8)[1].min(0)
    print("Final",cat,path.stem,low.round(2),flush=True)
    z.check_shoulders(pos,rot)
    assert np.all(low[:4]>=-.15), (path,low)
    events = sorted(events,key=lambda e:e[0])
    b.write_hkx(path,pos,u.stable_signs(u.unit(rot)),duration,events)
    if cat in ('Waraxe', 'Mace'):
        step = int(path.parent.name.rsplit('Paired', 1)[1]) if path.name == CW else None
        path.write_bytes(fit_short_weapon(cat, path.name, path.read_bytes(), step))
    clip = Clip(path.read_bytes())
    errors,warnings,hits = timeline(clip,classify(path))
    assert not errors and not warnings, (path,errors,warnings)
    if 'Short' in path.stem:
        assert not hits
    else:
        assert len(hits)==2 and len(clip.times('HitFrame'))==len(clip.times('HitFrame.Left'))==1
    print(path.parent.name,path.name,clip.frames,round(duration,4),flush=True)


def ground(cat):
    if cat == 'Mace':
        import paired_anatomy
        idle = OAR/'Mace Paired Idle'
        (STAGE/idle).mkdir(parents=True, exist_ok=True)
        (STAGE/idle/'config.json').write_bytes((MOD/idle/'config.json').read_bytes())
        paired_anatomy.build_idle(STAGE/idle/'dw1hm1hmidle.hkx')
    index, run = SETS[cat]
    steps = [er.action(index, action, False) for action in ACTIONS[:3]]
    left = np.array([d['cancel_left'] for d in steps])
    windows = np.round(CYCLE[cat]*left/left.sum(),5)
    windows[-1] += CYCLE[cat]-windows.sum()
    move,blend = [],[]
    for i,action in enumerate(ACTIONS[:4]):
        sprint = i==3
        w = run if sprint else index
        d = er.action(w,action,False)
        key = d['source']
        pos,rot = load_fit(cat, action)
        hits = dlc.hit_nodes(w,action,key,False)
        assert len(hits)==2 and {h[2][0] for h in hits}=={'WEAPON','SHIELD'}
        # The DLL factors out the existing HKX sample interval when applying
        # weapon speed. Retime poses, translations and events together.
        tick = (1/36 if cat!='Waraxe' else 2/81) if sprint else 7/225
        seconds = tick if sprint else windows[i]/d['cancel_left']
        last = min(len(pos)//2,int(d['cancel_move'])+ec.TAIL)
        c = ec.Clip(dlc.era_info(d),0,last,speed=1/(30*seconds))
        events = ec.attack_events(c,windows=['','Left'] if sprint else [''],cancel='cancelLeft',hits=hits,quiet=True)
        events += [(0.,'STB_EC_RootMotion'),(c.duration-.016,'attackStop')]
        events = dlc.correct_hit_events(events,c.duration)
        frames = int(round(c.duration*2/tick))
        duration = frames*tick/2
        t = np.minimum(np.arange(frames+1)*tick/seconds,2*last)
        motion = ec.motion_events(c)
        times = np.array([v[0] for v in motion])
        xyz = np.array([v[1].split()[1:] for v in motion],float)
        clock = np.arange(frames+1)*tick/2
        path = np.column_stack([np.interp(clock,times,column) for column in xyz.T])
        path[-1] = xyz[-1]
        events += [(tm,'animmotion %.2f %.2f %.2f'%tuple(pt)) for tm,pt in zip(clock,path)]
        target = folder(cat,'Paired'+str(1 if sprint else i+1))/(RUN if sprint else CW)
        emit(target,u.interpolate(pos,t),u.interpolate(rot,t,True),duration,events)
        if not sprint:
            move.append((d['cancel_move']-min(h[0] for h in hits)+1)*seconds)
            blend.append(bevy()[1][key][0]/30)
    return move,blend


def jumping(cat):
    index = SETS[cat][0]
    info = er.SRC.weapon(er.extract.WEAPONS[index][1])
    file = 'a'+str(info['category'])
    tag = 'PairedJump'
    air = {'source':source(cat,tag)[0]}
    full,short = [er.action(index,action,False) for action in ACTIONS[-2:]]
    for data in (air,full,short):
        data['frames'] = er.frames_of(data['source'])
    for data,number in [(full,34570),(short,34571)]:
        data['cancel_jump'] = er.extract.first(er.SRC.anim(file,number),er.extract.F_CANCEL_JUMP)
    raw = [jump.raw_hits(er,file,number,info['variation'],tag) for number in [34530,34570]]
    air_hits,land_hits = dlc.shared_jump_hits(*raw)
    common,end,windows = jump.events_for(ec,air_hits,land_hits,(air['frames']-1)/30,cat.lower())
    linked = dict(air=air,full=full,short=short,attack_events=common,hit_end=end,
                  phase_offset=full['frames']-short['frames'],windows=windows)
    # Keep the damage table's landing recovery. Scale all three clips, including
    # their phase markers, by the same factor to keep a single contact timeline.
    scale = (35 if cat=='Waraxe' else 37)/full['cancel_light']
    dest = folder(cat,'Pair Jump')/'TSW'
    for mode,name,action in zip(['air','full','short'],JUMPS,ACTIONS[4:]):
        pos,rot = load_fit(cat,action)
        if cat in ('Club','Waraxe') and mode!='short':
            rot=aim_short_heads(pos,rot)
        if mode=='air':
            last = pos[-1].copy(),rot[-1].copy()
        if mode=='short':
            # Enter a late landing from the held airborne pose, without
            # triggering either weapon a second time.
            steps=14
            x=np.arange(steps)/steps
            weight=x**3*(10+x*(-15+6*x))
            sample=np.arange(steps)*weight
            translation=last[0]-pos[0]
            turn=u.qlog(er.qmul(last[1],er.qinv(rot[0])))
            pos[:steps]=u.interpolate(pos,sample)+(1-weight[:,None,None])*translation
            rot[:steps]=er.qmul(u.qexp((1-weight[:,None,None])*turn),u.interpolate(rot,sample,True))
        events=[]
        for time,text in jump.mode_events(linked,mode,u.legacy.cal['motion_scale']):
            if text.startswith(('STB_JumpPhaseOffset:','STB_JumpAirHitEnd:')):
                label,val=text.split(':')
                text=f'{label}:{float(val)*scale:.6f}'
            events.append((time*scale,text))
        emit(dest/(name+'.hkx'),pos,rot,(len(pos)-1)*scale/60,events)


def build():
    values={}
    for cat in SETS:
        values[cat]=ground(cat)
        jumping(cat)
    write_ini(values)


def write_ini(values):
    ini=(MOD/INI).read_bytes()
    for cat in ('Waraxe','Mace'):
        move,blend=values[cat]
        if cat=='Mace':
            # Same runtime type for clubs and maces. Wait for the longer
            # recovery before allowing movement to interrupt either pose.
            move=np.maximum(move,values['Club'][0])
            blend=np.maximum(blend,values['Club'][1])
        block=['Paired = 3']
        for field,items in [('Move',move),('Blend',blend)]:
            block.extend(f'{field}Paired{i} = {v:.3f}' for i,v in enumerate(items,1))
        start=ini.index(b'Paired = ',ini.index(('['+cat.lower()+']').encode()))
        stop=ini.index(b'\n',ini.index(b'BlendPaired3',start))+1
        if ini[stop:].startswith(b'BlendPaired4'):
            stop=ini.index(b'\n',stop)+1
        eol=b'\r\n' if b'\r\n' in ini else b'\n'
        ini=ini[:start]+eol.join(v.encode() for v in block)+eol+ini[stop:]
    (STAGE/INI).parent.mkdir(exist_ok=True,parents=True)
    (STAGE/INI).write_bytes(ini)
def inspect_pose(cat,pos,rot,subdiv=4):
    # Evaluate the same tapered arms as the fitter also BETWEEN output keys.
    t=np.arange(subdiv*(len(pos)-1)+1)/subdiv
    pos=u.interpolate(pos,t)
    rot=u.interpolate(rot,t,True)
    n=len(t)
    seg=geometry(cat)
    gr=u.Grip((-20,20),seg,None,seg,weapon_limb_checks=True)
    s=z.PairSolver(pos,rot,rot,gr,np.zeros(n),np.zeros((n,3)),z.body_envelope(),clavicle_prior=0.)
    p,q=er.fk(er.S_PARENTS,pos,rot)
    p,q=p[:,None,s.order],q[:,None,s.order]
    shape=s.segments(np.arange(n),p,q)
    body=s.clearance(p,q,*shape)[:,0]
    limbs=s.limb_clearance(*shape)[:,0]
    weapons=s.weapon_clearance(*shape)[:,0]
    points=z.shoulder_points(pos,rot[:,z.CLAVICLES])
    span=u.norm(points[:,0]-points[:,1])
    fields=np.stack([body[:,:18].min((1,2)),body[:,18:].min((1,2)),limbs.min(1),weapons.min(1),
                     span-23,32-span],axis=1)
    return t,fields


def refine(cat,pos,rot):
    # Work in output time, after resampling. Use overlapping solid head
    # capsules while solving, then recheck the full transverse sections.
    n=len(pos)
    seg=geometry(cat)
    if cat=='Waraxe':
        seg=(((0,-12,0),(0,32,0),2.),((-12,26,0),(-12,36,0),2.6),
             ((-7,23,0),(-7,40,0),3.4),((-11,32,0),(8,32,0),3.3))
    if cat=='Mace':
        seg=(((0,-13,0),(0,35,0),2.),((0,35,0),(0,43,0),7.4))
    grip=u.Grip((-20,20),seg,None,seg,weapon_limb_checks=True)
    for count in range(3):
        t,fields=inspect_pose(cat,pos,rot)
        bad=(fields<[-.1,-.1,-.1,-.1,.02,.02]).any(1)
        if not bad.any():
            break
        if count:
            grip=u.Grip((-20,20),geometry(cat),None,geometry(cat),weapon_limb_checks=True)
        active=np.min(abs(np.arange(n)[:,None]-t[bad]),axis=1)<4
        s=z.PairSolver(pos,rot,rot,grip,np.zeros(n),np.zeros((n,3)),z.body_envelope(),clavicle_prior=0.)
        s.prepare_shoulders()
        s.release=None
        s.direction_weight=np.ones((n,3))
        s.midpoint_checks=True
        s.weapon_margin[:]=.75
        s.body_margin[:]=.65
        s.pose_smooth_sigma=1.6
        s.stay[:5]=np.radians(3.)
        initial=np.zeros((n,len(s.joints),3))
        delta=s.solve(initial=initial,iterations=0,smooth_iterations=8,active=active)
        rot=s.rotations(delta)
        z.continuous_twists(rot)
        rot=u.stable_signs(u.unit(rot))
    return pos,rot


def aim_short_heads(pos,rot):
    # The left blade of a long greatsword sweeps into the target after
    # the grip has already passed outside it. Bring the shorter head inward.
    _,world=er.fk(er.S_PARENTS,pos,rot)
    frame=np.arange(len(pos))
    w=np.clip(1-abs(frame-38.5)/6.,0,1)
    w=w*w*(3-2*w)
    ix=u.ARMS['L'][1]
    parent=world[:,er.S_PARENTS[ix]]
    axis=u.qexp(np.radians(np.array([0.,0.,-17.5]))*w[:,None])
    rot[:,ix]=er.qmul(er.qinv(parent),er.qmul(axis,world[:,ix]))
    z.continuous_twists(rot)
    return rot

def swept_fix(cat,pos,rot,arms_only=False):
    # Solve collisions between keys at 240 Hz and project the correction
    # onto both adjacent keys, without changing the shipped playback rate.
    grip=u.Grip((-20,20),geometry(cat),None,geometry(cat),weapon_limb_checks=True)
    for count in range(10):
        t,fields=inspect_pose(cat,pos,rot)
        bad=np.flatnonzero((fields<[-.08,-.08,-.08,-.08,0.,0.]).any(1))
        if not len(bad):
            break
        ids=np.unique(np.clip(bad[:,None]+np.arange(-2,3),0,len(t)-1))
        densepos=u.interpolate(pos,t[ids])
        denserot=u.interpolate(rot,t[ids],True)
        s=z.PairSolver(densepos,denserot,denserot,grip,np.zeros(len(ids)),np.zeros((len(ids),3)),
                     z.body_envelope(),clavicle_prior=0.,
                     joint_names=[er.S_NAMES[j] for j in z.ARM] if arms_only else None)
        s.prepare_shoulders()
        s.release=None
        s.direction_weight=np.ones((len(ids),3))
        s.body_margin[:]=.8
        s.weapon_margin[:]=.9
        if not arms_only:
            s.stay[:5]=np.radians(2.)
        delta=np.zeros((len(ids),len(s.joints),3))
        damping=np.full(len(ids),.03)
        dim=len(s.joints)*3
        perturb=(np.eye(dim)*1e-4).reshape(dim,len(s.joints),3)
        for _ in range(4):
            for ix in range(0,len(ids),10):
                s.iterate(delta,np.arange(ix,min(ix+10,len(ids))),damping,perturb,None)
        weights=np.maximum(0,1-np.abs(t[ids,None]-np.arange(len(pos))))
        system=weights.T@weights+.2*np.eye(len(pos))
        step=np.linalg.solve(system,weights.T@delta.reshape(len(ids),-1)).reshape(len(pos),-1,3)
        rot[:,s.joints]=er.qmul(rot[:,s.joints],u.qexp(step))
        z.continuous_twists(rot)
        rot=u.stable_signs(u.unit(rot))
    return rot

def axe_followthrough(pos,rot):
    """Clear the wide heads on both crossings and the left thigh on recovery.
    Times use the 60 Hz a040_034200 timeline, before weapon speed scaling.
    """
    for _ in range(5):
        old=rot.copy()
        for ix in z.ARM:
            rot[76:99,ix]=u.unit(.25*old[75:98,ix]+.5*old[76:99,ix]+.25*old[77:100,ix])
    def offset(bone,weight,angles):
        _,world=er.fk(er.S_PARENTS,pos,rot)
        parent=world[:,er.S_PARENTS[bone]]
        delta=u.qexp(np.radians(angles)*weight[:,None])
        rot[:,bone]=er.qmul(er.qinv(parent),er.qmul(delta,world[:,bone]))
    frames=np.arange(len(pos))
    w=np.clip(1-abs(frames-90)/8.,0,1)
    offset(u.ARMS['L'][1],w*w*(3-2*w),[5,-20,32])
    for center,radius,left,right in [
        (19,10,[-4.71,-2.42,.37],[8.47,2.53,-10.89]),
        (48,9,[1.02,-.28,2.08],[2.5,-1.1,-3.12]),
        (80,7,[1.49,-13.91,-.33],[-.77,9.75,-4.01]),
        (89,10,[8.50,-14.91,9.39],[0,0,0])]:
        weight=np.cos(np.pi*np.clip((frames-center)/radius,-1,1)/2)**2
        for side,ang in zip('LR',(left,right)):
            offset(u.ARMS[side][-1 if center==89 else 1],weight,ang)
    z.continuous_twists(rot)
    return u.stable_signs(u.unit(rot))

def fit_one(item):
    cat, action = item
    if not (OUT/f'{cat}-{action}.npz').exists():
        fit(cat,action)


def prepare():
    OUT.mkdir(exist_ok=True,parents=True)
    with ProcessPoolExecutor(max_workers=6) as pool:
        list(pool.map(fit_one,[(cat,act) for cat in SETS for act in ACTIONS]))


if __name__ == '__main__':
    import sys
    if len(sys.argv)>1:
        cat=sys.argv[1]
        ground(cat)
        jumping(cat)
    else:
        prepare()
        build()
