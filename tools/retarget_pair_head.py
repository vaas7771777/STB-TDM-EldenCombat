"""Audit Bevy head axes and fit the calibrated look direction over the Skyrim chest."""
import struct
from pathlib import Path
import numpy as np
from retarget_reference import er, u, alignment
from retarget_scan import rows
from universal_retarget_stb import ARM, TWIST, fit_head
from hkx_reader import Clip
from hkx_profiles import OAR

MOD=Path(__file__).resolve().parents[1]/'mods/Elden Combat'
HEAD, NECK, CHEST=[er.S_IDX[n] for n in ('NPC Head [Head]','NPC Neck [Neck]','NPC Spine2 [Spn2]')]


def head_axes(keys):
    """The first three Bevy triplets after joint positions are the Head basis."""
    found={}
    with (Path(er.SANDBOX)/'assets/player_anims.bin').open('rb') as f:
        def name():
            return f.read(f.read(1)[0]).decode()
        magic,n,m,count=struct.unpack('<4sIII',f.read(16))
        joints=[name() for _ in range(n)]
        axes=[name() for _ in range(m)]
        assert magic==b'ERAN' and 'Head' in joints
        for _ in range(count):
            key=name()
            _,frames=struct.unpack('<fI',f.read(8))
            size=frames*(n*3+m*9)*4
            if key not in keys:
                f.seek(size,1)
                continue
            block=np.frombuffer(f.read(size),'<f4').reshape(frames,-1)
            col=n*3+9*axes.index('Head')
            found[key]=block[:,col:col+9].reshape(-1,3,3)[:,:,[0,2,1]]*[-1.,1.,1.]
    return found


def target_head(key,pose,axes):
    _,q=er.er_globals(key,len(axes))
    head=q[:,er.E_IDX['Head']]
    # Source unit axes, expressed in the Skyrim coordinate system.
    expected=er.qrot(head[:,None,:],er.M.T)
    assert np.abs(expected-axes).max()<.0001, key
    _,reference=er.retarget(key,len(axes),u.legacy.cal)
    time,meta=alignment(pose,reference)
    assert meta['offset_30fps']==0 and meta['median_deg']<10,meta
    return u.interpolate(er.qmul(head,np.array(u.legacy.cal['offsets'][er.S_NAMES[HEAD]])),time,True)


def clear_head(x,track):
    """Move the neck away from the rising arms, compensating at the skull.
    This keeps the calibrated world look independent of the clearance solve.
    """
    import universal_retarget_stb as z
    p=x[:,:,:3]
    q=u.unit(x[:,:,4:8])
    n=len(p)
    body=[e for e in z.body_envelope() if e.name=='head']
    solver=z.CoupledSolver(p,q,q,u.Grip((-20,20),()),np.zeros(n),np.zeros((n,3)),body,clavicle_prior=0.)
    world,angles=er.fk(er.S_PARENTS,p,q)
    start,end,radius=solver.segments(np.arange(n),world[:,None,solver.order],angles[:,None,solver.order])
    combined=er.qmul(track[:,0],track[:,1])
    head=er.qmul(angles[:,CHEST],combined)
    offset=er.qrot(head[:,None],solver.body_centers)
    inv=er.qinv(er.qmul(head[:,None],solver.body_rest))
    def gaps(delta):
        tilt=er.qmul(track[:,None,0],u.qexp(delta))
        neck=er.qmul(angles[:,None,CHEST],tilt)
        origin=world[:,None,NECK]+er.qrot(neck,p[:,None,HEAD])
        center=origin[:,:,None]+offset[:,None]
        radii=solver.body_radii+radius[:,None,None]
        a=er.qrot(inv[:,None,None],start[:,:,:,None]-center[:,:,None])/radii
        b=er.qrot(inv[:,None,None],end[:,:,:,None]-center[:,:,None])/radii
        v=b-a
        t=np.clip(-np.sum(a*v,-1)/np.maximum(np.sum(v*v,-1),1e-10),0,1)
        return ((u.norm(a+v*t[...,None])-1)*np.min(radii,axis=-1)).min((2,3))
    # Regularize changes across time. Limit correction to maintain a
    # natural cervical bend where the original shoulder is already high.
    adjust=np.zeros((n,3))
    for _ in range(24):
        sample=gaps(adjust[:,None]+np.vstack([np.zeros(3),np.eye(3)*.001]))
        J=(sample[:,1:]-sample[:,:1])/.001
        move=J*(np.maximum(0,.35-sample[:,:1])/(np.sum(J*J,1,keepdims=True)+2.))
        adjust+=.5*move
        adjust*=np.minimum(1,np.radians(22)/np.maximum(u.norm(adjust),1e-8))[:,None]
        adjust[1:-1]=.25*adjust[:-2]+.5*adjust[1:-1]+.25*adjust[2:]
    for _ in range(4):
        adjust[1:-1]=.25*adjust[:-2]+.5*adjust[1:-1]+.25*adjust[2:]
    neck=er.qmul(track[:,0],u.qexp(adjust))
    head=er.qmul(er.qinv(neck),combined)
    return np.stack([neck,head],axis=1)



def shoulders(x,track):
    import retarget_pairs as pairs
    from retarget_pairs import z,a
    pos=x[:,:,:3].copy()
    rot=u.unit(x[:,:,4:8].copy())
    rot[:,[NECK,HEAD]]=track
    pos[:,a.SHIELD],rot[:,a.SHIELD]=a.shield_transform('Kw Katana','Kw Katana')
    seg=pairs.geometry("Kw Katana")
    gr=u.Grip((-10,10),seg,None,seg,weapon_limb_checks=True)
    n=len(pos)
    solver=z.PairSolver(pos,rot,rot,gr,np.zeros(n),np.zeros((n,3)),z.body_envelope(),
                            joint_names=[er.S_NAMES[j] for j in z.ARM],clavicle_prior=0.)
    solver.prepare_shoulders()
    solver.stay[:]=np.radians(16.)
    solver.release=None
    solver.direction_weight=np.ones((n,3))*2
    solver.body_margin[:]=.55
    solver.limb_margin[:]=.55
    solver.pose_smooth_sigma=2.
    delta=np.zeros((n,len(solver.joints),3))
    for it in (12,8):
        delta=solver.solve(initial=delta,iterations=0,smooth_iterations=it)
        solved=solver.rotations(delta)
        print(z.shoulder_report(pos,solved),flush=True)
        solver.midpoint_checks=True
    z.continuous_twists(solved)
    return u.stable_signs(u.unit(solved))[:,z.ARM+z.TWIST]


def finish_arms(x,step,source,clip):
    import retarget_pairs as pairs
    from retarget_pairs import a,z
    pos=x[:,:,:3].copy()
    rot=x[:,:,4:8].copy()
    pos[:,a.SHIELD],rot[:,a.SHIELD]=a.shield_transform('Kw Katana','Kw Katana')
    rot=pairs.swept_fix('Kw Katana',pos,rot,arms_only=True)
    if step==4:
        # Keep the two blades on separate arcs in a029_034030 recovery.
        # The local clearance solver alone can pass through the other blade.
        w=np.cos(np.pi*np.clip((np.arange(len(rot))-65)/10,-1,1)/2)**2
        for side,ang in zip('LR',([3.87,16.14,1.47],[6.55,5.08,-1.53])):
            ix=u.ARMS[side][-1]
            rot[:,ix]=er.qmul(rot[:,ix],u.qexp(w[:,None]*np.radians(ang)))
        z.continuous_twists(rot)
        # The blades stop cutting at key 56. Once the wrists settle, do
        # not let alternating per-key collision corrections drive them.
        assert clip.frames == 123 and round(clip.times('Collision_AttackEnd')[0]/clip.dt) == 56
        z.stabilize_arm_recovery(source[:,:,4:8],rot,59,75)
    low=pairs.inspect_pose('Kw Katana',pos,rot,8)[1].min(0)
    assert np.all(low[:4]>=-.15),low
    z.check_shoulders(pos,rot)
    return rot[:,z.ARM+z.TWIST]


def report(q,ref):
    vel=np.degrees(u.qlog(er.qmul(er.qinv(q[:-1]),q[1:])))
    speed=u.norm(vel)
    error=er.angle(er.qmul(er.qinv(q),ref))
    return [round(float(x),2) for x in (error.max(),np.median(error),speed.max(),u.norm(np.diff(vel,axis=0)).max())]


def build(dest,source,steps=range(1,5)):
    actions={i:er.action(5,f'PairedLight{i}',False)['source'] for i in steps}
    axes=head_axes(actions.values())
    for i,key in actions.items():
        path=OAR/f'Kw Katana Paired{i}'/'DW1HM1HM_PowerAttack.hkx'
        data=bytearray((source/path).read_bytes())
        clip=Clip(data)
        x=rows(clip)
        p,q=er.fk(er.S_PARENTS,x[:,:,:3],u.unit(x[:,:,4:8]))
        target=target_head(key,x,axes[key])
        track=clear_head(x,fit_head(q[:,CHEST],target))
        pose=np.frombuffer(clip.pose,'<f4').reshape(clip.frames,clip.tracks,12)
        pose[:,[NECK,HEAD],4:8]=u.stable_signs(u.unit(track))
        pose[:,ARM+TWIST,4:8]=shoulders(rows(clip),pose[:,[NECK,HEAD],4:8].astype(float))
        pose[:,ARM+TWIST,4:8]=finish_arms(rows(clip),i,x,clip)
        fixed=Clip(data)
        y=rows(fixed)
        new_p,new_q=er.fk(er.S_PARENTS,y[:,:,:3],u.unit(y[:,:,4:8]))
        # Peak error and successive head steps in model space catch snaps
        # that a check of the two individual local tracks can miss.
        peak,median,step,accel=report(new_q[:,HEAD],target)
        if peak>32 or median>7 or step>max(12,report(target,target)[2]+1) or accel>9:
            raise ValueError((key,peak,median,step,accel))
        print(key,report(q[:,HEAD],target),'->',report(new_q[:,HEAD],target),
              'early',report(new_q[:27,HEAD],target[:27]),'max head position shift',u.norm(new_p[:,HEAD]-p[:,HEAD]).max())
        x[:,[NECK,HEAD]+ARM+TWIST,4:8]=y[:,[NECK,HEAD]+ARM+TWIST,4:8]
        assert np.array_equal(x,y) and clip.events==fixed.events
        (dest/path).parent.mkdir(exist_ok=True,parents=True)
        (dest/path).write_bytes(data)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('source',type=Path,help='Elden Combat folder before the correction (0d6ad46)')
    parser.add_argument('--dest',type=Path,default=MOD.parents[1]/'build/paired-heavy/stage')
    parser.add_argument('--steps',type=int,nargs='+',default=range(1,5))
    args=parser.parse_args()
    build(args.dest,args.source,args.steps)
