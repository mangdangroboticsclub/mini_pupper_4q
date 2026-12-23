"""tools/patch_m_js.py -- the UNO Q's changes to the web app (assets/m.js, firmware-dev's built pwa-claw).

Run after copying a new www/m.js into assets/ (README "Updating from firmware-dev"):

    python tools/patch_m_js.py

Each change is applied once: running it again changes nothing. A change whose anchor is gone (a new app) is
reported and the file is left as it is.

  sprint   Store -> RL skills: "4Q RL Sprint", the built-in policy "sprint" (python/policies/sprint.mpxp,
           port_from_esp.py hook_sprint_builtin). The RL sheet's forward speeds, run times and stick range come
           from the skill when it has them (speeds / durations / cmd_max), so the sprint shows
           Sprint 0.5 / 0.6 / 0.7 m/s and runs of 2 / 3 / 5 s; the walk keeps its own.
  gallop   Store -> RL skills: "4Q Gallop · Fluid" (gallop_k3da) and "4Q Gallop · Steady" (gallop_fdb), the
           built-ins from mini_pupper_4_rl gallop_sku1 (format 2, a stride clock): forward only, 0.4 / 0.45 /
           0.5 m/s, runs of 3 / 5 / 8 s (a skill's `duration` picks the run time it opens with).
  hop      Store -> RL skills: "4Q Frog Hop" (frog_hop, the KAIST hop): forward only, 0.4 / 0.5 / 0.6 m/s.
  moves    Home controller: which buttons are walks (released -> "none") and which are tricks that play to the
           end (Scared, Look around, Scratch, Push-ups ...) comes from GET /v1/robot/moves, asked once when the
           page opened. If that one request failed (the robot busy) every button counted as a walk, so lifting the
           finger sent "none" and stopped the trick, mostly before it had moved. Now the list is asked again until
           it comes, and until then the tricks are known by name (the Character / TrajOpt moves, the flips, the
           one-shot moves of robot.cpp gait_is_continuous).
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MJS = os.path.join(os.path.dirname(HERE), "assets", "m.js")

SPRINT_SKILL = (
    '{id:"rl_4q_sprint",policy:"sprint",title:"4Q RL Sprint",'
    'tagline:"Runs straight ahead at up to 0.7 m/s, learned in simulation",'
    'description:"A fast run learned with reinforcement learning for the Mini Pupper 4Q. It holds its heading by '
    'itself. Pick a speed and a short run, and give it room: at 0.7 m/s it covers 2 m in 3 s. Start at 0.5 m/s on '
    'a smooth, open floor.",'
    'robot:"sku1",modes:["forward","omni"],'
    'speeds:[{v:.5,label:"Sprint 0.5"},{v:.6,label:"Sprint 0.6"},{v:.7,label:"Sprint 0.7"}],'
    'durations:[{s:2,label:"2 s"},{s:3,label:"3 s"},{s:5,label:"5 s"}],duration:3,'
    'cmd_max:[.7,.12,.4],'
    'tags:["sprint","fast"],author:"MangDang",price:"Free"}')

GALLOP_SPEEDS = ('speeds:[{v:.4,label:"Gallop 0.4"},{v:.45,label:"Gallop 0.45"},{v:.5,label:"Gallop 0.5"}],'
                 'durations:[{s:3,label:"3 s"},{s:5,label:"5 s"},{s:8,label:"8 s"}],duration:3,cmd_max:[.5,0,.4],')
GALLOP_SKILLS = (
    '{id:"rl_4q_gallop_fdb",policy:"gallop_fdb",title:"4Q Gallop · Steady",'
    'tagline:"A real gallop on a 3.5 Hz stride, learned in simulation",'
    'description:"A gallop learned with reinforcement learning on a stride taken from galloping dogs. The steadiest '
    'on the real robot: it ran 8 s at 0.45 to 0.5 m/s on a glossy floor without falling. It holds its heading by '
    'itself and steps for 2 to 4 s after a stop. Give it room: 4 m at 0.5 m/s for 8 s.",'
    'robot:"sku1",modes:["forward"],' + GALLOP_SPEEDS +
    'tags:["gallop","fast"],author:"MangDang",price:"Free"},'
    '{id:"rl_4q_gallop_k3da",policy:"gallop_k3da",title:"4Q Gallop · Fluid",'
    'tagline:"The smoothest-looking gallop, with the quietest stop",'
    'description:"A gallop learned with reinforcement learning, with a lighter pull on the hips: the most fluid look '
    'at 0.5 m/s and the quietest stop. It drifts to the left and its heading wanders, so give it room on every '
    'side. In one 8 s test the fall rule stopped it at 7.9 s; start with 3 s runs.",'
    'robot:"sku1",modes:["forward"],' + GALLOP_SPEEDS +
    'tags:["gallop","fast"],author:"MangDang",price:"Free"}')

HOP_SKILL = (
    '{id:"rl_4q_frog_hop",policy:"frog_hop",title:"4Q Frog Hop",'
    'tagline:"Hops forward like a frog, learned in simulation",'
    'description:"A hopping run learned with reinforcement learning: the legs push off together and it bounds '
    'straight ahead, holding its heading by itself. Forward only. Start at 0.4 m/s on a smooth, open floor with '
    'room in front.",'
    'robot:"sku1",modes:["forward"],'
    'speeds:[{v:.4,label:"Hop 0.4"},{v:.5,label:"Hop 0.5"},{v:.6,label:"Hop 0.6"}],'
    'durations:[{s:2,label:"2 s"},{s:3,label:"3 s"},{s:5,label:"5 s"}],duration:3,cmd_max:[.6,0,.4],'
    'tags:["hop","fast"],author:"MangDang",price:"Free"}')

# the moves that play to the end by themselves (robot.cpp gait_is_continuous false): known before the list comes
ONE_SHOTS = ("init roll pitch stretch jump jumpfwd testspeed bowback bodycycle headellipse frontkick longjump farjump "
             "charshow hiptest spin90 spin90_max bow chase cower dig look paw scratch shake trot wakeup tripod climb "
             "rearclap situp surrender runningman moonwalk sixseven pushup climb7_flow_proud").split()
MOVES_RETRY = (
    'let ee=null;const __mpxOneShot=new Set(' + repr(ONE_SHOTS).replace("'", '"').replace(", ", ",") + ');'
    '(function __mpxMoves(n){const again=()=>setTimeout(()=>__mpxMoves(n+1),Math.min(1e4,1e3*(n+1)));'
    'fetch("/v1/robot/moves",{cache:"no-store"}).then(e=>e.ok?e.json():null).then(e=>{e&&Array.isArray(e.moves)?'
    '(ee=new Set(e.moves.filter(e=>e.continuous).map(e=>e.name))):again()}).catch(again)})(0);'
    'const te=e=>ee?ee.has(e):!(__mpxOneShot.has(e)||/flip/.test(e))')

# (name, anchor, replacement, marker that shows it is in)
CHANGES = [
    ("sprint: the Store's skill card",
     'author:"MangDang",price:"Free"}],Nd={',
     'author:"MangDang",price:"Free"},' + SPRINT_SKILL + ',' + GALLOP_SKILLS + ',' + HOP_SKILL + '],Nd={',
     'id:"rl_4q_sprint"'),
    ("sprint: the sheet's forward speeds from the skill",
     'const o=[{v:.05,label:"Slow"},{v:.08,label:"Normal"},{v:.12,label:"Fast"}];let c=hs(.08)',
     'const o=t.skill.speeds||[{v:.05,label:"Slow"},{v:.08,label:"Normal"},{v:.12,label:"Fast"}];'
     'let c=hs(t.skill.speeds?t.skill.speeds[0].v:.08)',
     'const o=t.skill.speeds||'),
    ("sprint: the sheet's run times from the skill",
     'const u=[{s:10,label:"10 s"},{s:30,label:"30 s"},{s:120,label:"2 min"},{s:0,label:"Until Stop"}];let h=hs(30)',
     'const u=t.skill.durations||[{s:10,label:"10 s"},{s:30,label:"30 s"},{s:120,label:"2 min"},'
     '{s:0,label:"Until Stop"}];let h=hs(t.skill.durations?t.skill.duration||t.skill.durations[0].s:30)',
     'const u=t.skill.durations||'),
    ("sprint: the sheet's range before the policy is loaded",
     'Ln(s).cmd_max:[.12,.1,.6]),j=Rt(',
     'Ln(s).cmd_max:t.skill.cmd_max||[.12,.1,.6]),j=Rt(',
     'Ln(s).cmd_max:t.skill.cmd_max||'),
    ("sprint: its name on the RL page",
     'Me={walk:"Walk · 4Q",sku1v2_recovery:"Walk + get-up · 4Q"}',
     'Me={walk:"Walk · 4Q",sku1v2_recovery:"Walk + get-up · 4Q",sprint:"Sprint · 4Q",'
     'gallop_fdb:"Gallop · Steady · 4Q",gallop_k3da:"Gallop · Fluid · 4Q",frog_hop:"Frog Hop · 4Q"}',
     'sprint:"Sprint · 4Q"'),
    ("moves: the Home controller's list of moves, asked again until it comes",
     'let ee=null;fetch("/v1/robot/moves").then(e=>e.ok?e.json():null).then(e=>{e&&Array.isArray(e.moves)&&'
     '(ee=new Set(e.moves.filter(e=>e.continuous).map(e=>e.name)))}).catch(()=>{});const te=e=>!ee||ee.has(e)',
     MOVES_RETRY,
     '__mpxMoves'),
]


def main():
    with open(MJS, encoding="utf-8") as f:
        t = f.read()
    changed = missing = 0
    for name, anchor, new, marker in CHANGES:
        if marker in t:
            print("  in already:", name)
        elif t.count(anchor) == 1:
            t = t.replace(anchor, new, 1)
            changed += 1
            print("  applied:   ", name)
        else:
            missing += 1
            print("  NOT FOUND: ", name, "(%d matches): the app changed, update tools/patch_m_js.py" % t.count(anchor))
    if changed:
        with open(MJS, "w", encoding="utf-8", newline="") as f:
            f.write(t)
    print("assets/m.js: %d applied, %d not found" % (changed, missing))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
