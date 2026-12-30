/**
 * RL skills: policies trained in simulation (walks, one-shot motions, get-ups) that run on the robot's own
 * ESP32-S3 (firmware main/rl/, GET/POST /v1/policy). The ones listed here are
 * built into the firmware (main/rl/policies/), and the Store shows whether this
 * robot has them; RL skills published in the Store are installed from it
 * (rlStore.js) and run as the robot's "custom" skill.
 *
 *   policy   the firmware's built-in id (GET /v1/policy "builtins")
 *   robot    the robot it was trained for ("sku1" | "sku2")
 *   modes    how it can be run: "omni" (the stick: forward, sideways, turning)
 *            and/or "forward" (one button, a fixed forward speed)
 */
export const RL_SKILLS = [
  {id: "rl_sku1v2_omni_walk", policy: "walk", title: "4Q RL Walk", tagline: "Walks in any direction and gets back up, learned in simulation", description: "A walk learned with reinforcement learning for the Mini Pupper 4Q, with its own get-up after a fall. It runs on the robot at 50 Hz: steer it forward, sideways and around with the stick, or let it walk straight ahead at a set speed.", robot: "sku1", modes: ["omni", "forward"], tags: ["walk", "omni"], author: "MangDang", price: "Free"},
  {id: "rl_4q_sprint", policy: "sprint", title: "4Q RL Sprint", tagline: "Runs straight ahead at up to 0.7 m/s, learned in simulation", description: "A fast run learned with reinforcement learning for the Mini Pupper 4Q. It holds its heading by itself. Pick a speed and a short run, and give it room: at 0.7 m/s it covers 2 m in 3 s. Start at 0.5 m/s on a smooth, open floor.", robot: "sku1", modes: ["forward", "omni"], speeds: [{v: 0.5, label: "Sprint 0.5"}, {v: 0.6, label: "Sprint 0.6"}, {v: 0.7, label: "Sprint 0.7"}], durations: [{s: 2, label: "2 s"}, {s: 3, label: "3 s"}, {s: 5, label: "5 s"}], duration: 3, cmd_max: [0.7, 0.12, 0.4], tags: ["sprint", "fast"], author: "MangDang", price: "Free"},
  {id: "rl_4q_gallop_fdb", policy: "gallop_fdb", title: "4Q Gallop \u00b7 Steady", tagline: "A real gallop on a 3.5 Hz stride, learned in simulation", description: "A gallop learned with reinforcement learning on a stride taken from galloping dogs. The steadiest on the real robot: it ran 8 s at 0.45 to 0.5 m/s on a glossy floor without falling. It holds its heading by itself and steps for 2 to 4 s after a stop. Give it room: 4 m at 0.5 m/s for 8 s.", robot: "sku1", modes: ["forward"], speeds: [{v: 0.4, label: "Gallop 0.4"}, {v: 0.45, label: "Gallop 0.45"}, {v: 0.5, label: "Gallop 0.5"}], durations: [{s: 3, label: "3 s"}, {s: 5, label: "5 s"}, {s: 8, label: "8 s"}], duration: 3, cmd_max: [0.5, 0, 0.4], tags: ["gallop", "fast"], author: "MangDang", price: "Free"},
  {id: "rl_4q_gallop_k3da", policy: "gallop_k3da", title: "4Q Gallop \u00b7 Fluid", tagline: "The smoothest-looking gallop, with the quietest stop", description: "A gallop learned with reinforcement learning, with a lighter pull on the hips: the most fluid look at 0.5 m/s and the quietest stop. It drifts to the left and its heading wanders, so give it room on every side. In one 8 s test the fall rule stopped it at 7.9 s; start with 3 s runs.", robot: "sku1", modes: ["forward"], speeds: [{v: 0.4, label: "Gallop 0.4"}, {v: 0.45, label: "Gallop 0.45"}, {v: 0.5, label: "Gallop 0.5"}], durations: [{s: 3, label: "3 s"}, {s: 5, label: "5 s"}, {s: 8, label: "8 s"}], duration: 3, cmd_max: [0.5, 0, 0.4], tags: ["gallop", "fast"], author: "MangDang", price: "Free"},
  {id: "rl_4q_frog_hop", policy: "frog_hop", title: "4Q Frog Hop", tagline: "Hops forward like a frog, learned in simulation", description: "A hopping run learned with reinforcement learning: the legs push off together and it bounds straight ahead, holding its heading by itself. Forward only. Start at 0.4 m/s on a smooth, open floor with room in front.", robot: "sku1", modes: ["forward"], speeds: [{v: 0.4, label: "Hop 0.4"}, {v: 0.5, label: "Hop 0.5"}, {v: 0.6, label: "Hop 0.6"}], durations: [{s: 2, label: "2 s"}, {s: 3, label: "3 s"}, {s: 5, label: "5 s"}], duration: 3, cmd_max: [0.6, 0, 0.4], tags: ["hop", "fast"], author: "MangDang", price: "Free"},
];

export const ROBOT_NAME = { sku1: "SKU1", sku2: "SKU2" };
