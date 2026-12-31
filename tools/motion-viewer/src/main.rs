//! Standalone viewer. Only change the working directory of this process.
use bevy::prelude::*;
use bevy::camera::RenderTarget;
use bevy::render::{RenderPlugin, render_resource::TextureFormat};
use std::{env, fs, path::Path};
include!(concat!(env!("OUT_DIR"), "/loader.rs"));

#[derive(Resource)]
struct Viewer {
    names: Vec<String>,
    roots: Vec<Vec<Vec3>>,
    current: usize,
    frame: f32,
    yaw: f32,
    pitch: f32,
    paused: bool,
    in_place: bool,
    speed: f32,
}

const LEFT: Color = Color::srgb(0.27, 0.88, 0.83);
const RIGHT: Color = Color::srgb(1.0, 0.57, 0.3);
const BODY: Color = Color::srgb(0.8, 0.85, 0.92);
const GRID: Color = Color::srgb(0.16, 0.21, 0.28);

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let demo = env::current_exe()?.with_file_name("demo");
    let dir = env::args_os().nth(1).map(std::path::PathBuf::from).unwrap_or(demo);
    if !dir.join("clips.txt").is_file() {
        return Err("usage: stb-motion BANK [--check | --snapshot]".into());
    }
    env::set_current_dir(dir)?;
    let names: Vec<String> = fs::read_to_string("clips.txt")?.lines().map(String::from).collect();
    if names.is_empty() { return Err("empty clip list".into()); }
    let clips = anim::Clips::load()?;
    let mut roots = vec![];
    for (i, name) in names.iter().enumerate() {
        let c = clips.get(name).ok_or("missing clip")?;
        if c.frames < 2 || clips.stride != 141 || !c.blend.is_finite() {
            return Err("invalid ERAN timeline or joint layout".into());
        }
        let path = format!("root-{i:03}.bin");
        let motion = if Path::new(&path).is_file() {
            let raw = fs::read(path)?;
            if raw.len() != c.frames*12 { return Err("bad root track length".into()); }
            raw.chunks_exact(12).map(|p| {
                let v = |j| f32::from_le_bytes(p[j..j+4].try_into().unwrap());
                Vec3::new(v(0), v(4), v(8))
            }).collect()
        } else { vec![Vec3::ZERO; c.frames] };
        let mut pose = vec![];
        for j in 0..2*c.frames-1 {
            clips.sample(c, j as f32 * 0.5, false, &mut pose);
            if !pose.iter().all(|v| v.is_finite()) || !motion[j/2].is_finite() {
                return Err("non-finite sample".into());
            }
            if j%2 == 0 {
                for joint in ["Head", "L_Weapon", "R_Weapon"] {
                    let k = clips.axes(joint);
                    let axis = |offset: usize| anim::vec3(&pose, k+offset);
                    // ERAN mirrors Z on each axis, so the determinant is negative.
                    if (axis(0).cross(axis(3)).dot(axis(6))+1.).abs() > 0.002 {
                        return Err("invalid joint basis".into());
                    }
                }
            }
        }
        println!("{name}: {} keys, {} samples, root {:.3} m", c.frames, 2*c.frames-1,
                 motion.last().unwrap().length());
        roots.push(motion);
    }
    if env::args_os().nth(2).as_deref() == Some(std::ffi::OsStr::new("--check")) {return Ok(());}
    let snapshot = env::args_os().nth(2).as_deref() == Some(std::ffi::OsStr::new("--snapshot"));
    if snapshot && Path::new("preview.png").exists() {
        return Err("preview.png already exists".into());
    }
    let mut app = App::new();
    if snapshot {
        app.add_systems(Update, capture);
    }
    app
        .add_plugins(DefaultPlugins.set(RenderPlugin {
            synchronous_pipeline_compilation: snapshot, ..default()
        }).set(WindowPlugin {
            primary_window: Some(Window { title: "STB Motion".into(), visible: !snapshot, ..default() }), ..default()
        }))
        .insert_resource(ClearColor(Color::srgb(0.046,0.062,0.094)))
        .insert_resource(clips)
        .insert_resource(Viewer {names, roots, current:0, frame:0., yaw:-0.55, pitch:0.17,
                                 paused:snapshot, in_place:false, speed:1.})
        .add_systems(Startup, move |mut commands: Commands, mut images: ResMut<Assets<Image>>| {
            let mut camera = commands.spawn(Camera2d);
            if snapshot {
                let img = Image::new_target_texture(1280,720,TextureFormat::Rgba8UnormSrgb,None);
                camera.insert(RenderTarget::Image(images.add(img).into()));
            }
        })
        .add_systems(Update, draw).run();
    Ok(())
}

fn capture(mut commands: Commands, target: Single<&RenderTarget, With<Camera2d>>,
           mut ticks: Local<u32>, mut exit: MessageWriter<AppExit>,
           mut v: ResMut<Viewer>, clips: Res<anim::Clips>) {
    use bevy::render::view::screenshot::{save_to_disk, Screenshot};
    *ticks += 1;
    v.frame = (clips.get(&v.names[0]).unwrap().frames-1) as f32 * 0.18;
    if *ticks == 24 {
        commands.spawn(Screenshot::image(target.as_image().unwrap().clone())).observe(save_to_disk("preview.png"));
    }
    if *ticks > 24 && Path::new("preview.png").is_file() {
        exit.write(AppExit::Success);
    } else if *ticks > 240 {
        exit.write(AppExit::error());
    }
}

fn draw(mut v: ResMut<Viewer>, clips: Res<anim::Clips>, keys: Res<ButtonInput<KeyCode>>,
        time: Res<Time>, mut window: Single<&mut Window>, mut lines: Gizmos) {
    use KeyCode::*;
    let dt = time.delta_secs();
    if keys.just_pressed(Space) { v.paused = !v.paused; }
    if keys.just_pressed(KeyM) { v.in_place = !v.in_place; }
    if keys.just_pressed(KeyS) { v.speed = if v.speed == 1. {0.25} else {1.}; }
    if keys.just_pressed(Tab) {
        v.current = (v.current+1)%v.names.len();
        v.frame = 0.;
    }
    let step = i32::from(keys.just_pressed(ArrowRight))-i32::from(keys.just_pressed(ArrowLeft));
    let held = |k| i32::from(keys.pressed(k)) as f32;
    v.yaw += (held(KeyD)-held(KeyA))*2.*dt;
    v.pitch = (v.pitch+(held(KeyW)-held(KeyX))*dt).clamp(-1.5,1.5);
    let clip = clips.get(&v.names[v.current]).unwrap();
    let last = (clip.frames-1) as f32;
    if step != 0 {
        v.paused = true;
        v.frame = (v.frame.round()+step as f32).clamp(0.,last);
    } else if !v.paused {
        v.frame = (v.frame+30.*dt*v.speed).rem_euclid(last);
    }
    window.title = format!("STB  /  {}    {:.1} / {}   {}    Tab: clip    Space: pause    arrows: step    A/D W/X: orbit    M: root    S: speed",
        v.names[v.current],v.frame,last,if v.paused {"paused"} else if v.speed<1. {"0.25x"} else {"1x"});
    let root = |f: f32| {
        let r = &v.roots[v.current];
        if v.in_place { Vec3::ZERO } else { r[f.floor() as usize].lerp(r[f.ceil() as usize],f.fract()) }
    };
    let center = root(v.frame)+Vec3::Y*0.98;
    let rotation = Quat::from_rotation_x(v.pitch)*Quat::from_rotation_y(v.yaw);
    let scale = (window.width()/3.6).min(window.height()/2.75);
    let project = |p: Vec3| (rotation*(p-center)).truncate()*scale;
    let origin = root(v.frame);
    for j in -12..=12 {
        let d = j as f32*0.5;
        let floor = |x,z| project(Vec3::new(x,0.,z));
        lines.line_2d(floor(d,-6.),floor(d,6.),GRID);
        lines.line_2d(floor(-6.,d),floor(6.,d),GRID);
    }
    let mut pose = vec![];
    clips.sample(clip,v.frame,false,&mut pose);
    let joint = |name: &str| project(origin+anim::vec3(&pose,clips.joint(name)));
    let mut chain = |names: &[&str], color: Color| {
        for edge in names.windows(2) {
            let a = joint(edge[0]);
            let b = joint(edge[1]);
            let n = (b-a).normalize_or_zero().perp();
            for w in -2..=2 { lines.line_2d(a+n*w as f32,b+n*w as f32,color); }
            lines.circle_2d(b,3.8,color);
        }
    };
    chain(&["Pelvis","Spine","Spine1","Spine2","Neck","Head"],BODY);
    chain(&["Spine2","L_Clavicle","L_UpperArm","L_Forearm","L_Hand","L_Weapon"],LEFT);
    chain(&["Spine2","R_Clavicle","R_UpperArm","R_Forearm","R_Hand","R_Weapon"],RIGHT);
    chain(&["Pelvis","L_Thigh","L_Calf","L_Foot","L_Toe0"],LEFT);
    chain(&["Pelvis","R_Thigh","R_Calf","R_Foot","R_Toe0"],RIGHT);
    lines.circle_2d(joint("Head"),scale*0.105,BODY);
    for (name,color) in [("L_Weapon",LEFT),("R_Weapon",RIGHT)] {
        let j = clips.joint(name);
        let a = clips.axes(name);
        let end = |p: &[f32], f| root(f)+anim::vec3(p,j)+anim::vec3(p,a+3).normalize_or_zero()*0.43;
        let tip = end(&pose,v.frame);
        let cross = anim::vec3(&pose,a).normalize_or_zero()*0.10;
        lines.line_2d(joint(name),project(tip),color);
        lines.line_2d(project(tip-cross),project(tip+cross),color);
        let mut prev = project(tip);
        let mut trail = vec![];
        for h in 1..=15 {
            let frame = v.frame-h as f32*0.5;
            if frame < 0. {break;}
            clips.sample(clip,frame,false,&mut trail);
            let point = project(end(&trail,frame));
            lines.line_2d(prev,point,color.with_alpha(1.-h as f32/16.));
            prev = point;
        }
    }
    let half = window.width()*0.4;
    let y = -window.height()*0.43;
    lines.line_2d(Vec2::new(-half,y),Vec2::new(half,y),GRID);
    let play = Vec2::new(half*(2.*v.frame/last-1.),y);
    lines.line_2d(Vec2::new(-half,y),play,LEFT);
    lines.circle_2d(play,5.,BODY);
}
