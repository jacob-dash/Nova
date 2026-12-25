'use strict';
// The Live2D body. Three layers are blended over the rig's own idle motion
// every frame:
//   face      what she feels      (emotion -> face parameters)
//   pose      what she is doing   (activity -> head, body, eyes, position)
//   impulses  one-shot gestures   (nod, shake, wink, dance, ...)
// Left alone long enough she gets drowsy and falls asleep (the 'drowsy' and
// 'sleeping' activities), and wakes with a start when you come back.
// app.js drives it through Avatar.setEmotion(), Avatar.gesture(), Avatar.mouth
// and Avatar.activity (a function returning the current activity name).
// She can also be touched with the mouse (pat, boop, poke, tug). Her body
// reacts here at once, and Avatar.onTouch(kind) tells app.js so she can speak.
const Avatar = (() => {
  const DEFAULT_MODEL = 'model/hiyori/Hiyori.model3.json';
  // ------------------------------------------------------------- face ----
  const FACE = {
    neutral:   { ParamMouthForm: 0.4 },
    happy:     { ParamMouthForm: 1, ParamEyeLSmile: 1, ParamEyeRSmile: 1, ParamCheek: 1, ParamBrowLY: 0.4, ParamBrowRY: 0.4 },
    smug:      { ParamMouthForm: 1, eyeOpen: 0.62, ParamEyeLSmile: 0.6, ParamEyeRSmile: 0.6, ParamBrowLY: -0.3, ParamBrowRY: 0.6 },
    angry:     { ParamMouthForm: -1, eyeOpen: 0.85, ParamBrowLY: -1, ParamBrowRY: -1, ParamBrowLAngle: -1, ParamBrowRAngle: -1, ParamBrowLForm: -1, ParamBrowRForm: -1 },
    sad:       { ParamMouthForm: -1, eyeOpen: 0.8, ParamBrowLAngle: 1, ParamBrowRAngle: 1, ParamBrowLForm: -1, ParamBrowRForm: -1 },
    surprised: { ParamMouthForm: -0.2, ParamBrowLY: 1, ParamBrowRY: 1, mouthMin: 0.5 },
    thinking:  { ParamMouthForm: -0.2, ParamBrowLY: 0.5, ParamBrowRY: -0.2 },
  };
  // The face she pulls when touched, held for a moment over her current emotion.
  const TOUCHED = {
    pet:   { ParamMouthForm: 1, eyeOpen: 0, ParamEyeLSmile: 1, ParamEyeRSmile: 1, ParamCheek: 1, ParamBrowLY: 0.3, ParamBrowRY: 0.3 },
    boop:  { ParamMouthForm: -0.3, ParamCheek: 0.8, ParamBrowLY: 1, ParamBrowRY: 1, mouthMin: 0.35 },
    cheek: { ParamMouthForm: -0.8, ParamCheek: 1, ParamBrowLY: -0.4, ParamBrowRY: -0.4, ParamBrowLForm: -0.6, ParamBrowRForm: -0.6 },
    tug:   { ParamMouthForm: -1, eyeOpen: 0, ParamBrowLY: 0.4, ParamBrowRY: 0.4, ParamBrowLAngle: 1, ParamBrowRAngle: 1, mouthMin: 0.45 },
    poke:  FACE.surprised,
    pout:  { ParamMouthForm: -1, eyeOpen: 0.75, ParamCheek: 1, ParamBrowLY: -1, ParamBrowRY: -1, ParamBrowLAngle: -1, ParamBrowRAngle: -1, ParamBrowLForm: -1, ParamBrowRForm: -1 },
  };
  // Ids that are not rig parameters; update() applies them by hand. Value = at rest.
  const REST = { eyeOpen: 1, mouthMin: 0, winkL: 0, winkR: 0 };
  const FACE_IDS = [...new Set([FACE, TOUCHED].flatMap(Object.values).flatMap(Object.keys).concat(Object.keys(REST)))];
  const face = Object.fromEntries(FACE_IDS.map((id) => [id, REST[id] ?? 0]));
  const touched = { look: null, until: 0 };
  const pull = (look, ms) => { touched.look = look; touched.until = performance.now() + ms; };

  // ------------------------------------------------------------- pose ----
  // Angles are degrees added to the idle motion. EyeX/EyeY (-1..1) take over
  // her gaze from the mouse when present. x/y are fractions of the stage and
  // zoom is a fraction of her size, so she can lean in, slide and hop.
  // CloseL/CloseR, Smile, Cheek and Mouth drive the face from 0 to 1.
  // Ears and TailCurl add to the fox rig's underlying motion; Heart shows the speech bubble of a rig that has one.
  const KEYS = ['AngleX', 'AngleY', 'AngleZ', 'BodyX', 'BodyY', 'BodyZ', 'Arms', 'ArmL', 'ArmR', 'EyeX', 'EyeY',
    'x', 'y', 'zoom', 'CloseL', 'CloseR', 'Smile', 'Cheek', 'Mouth', 'Ears', 'TailCurl', 'Heart'];
  const MOOD = {            // how each emotion carries the head and body
    neutral: {}, happy: { AngleY: 4, Ears: 0.35, TailCurl: 0.4 }, smug: { AngleZ: 8, AngleY: 5, BodyZ: 3, TailCurl: 0.5 },
    angry: { AngleY: -6, BodyY: 5, zoom: 0.03, Ears: -0.65 }, sad: { AngleY: -12, AngleZ: -4, BodyY: -4, EyeY: -0.5, EyeX: 0, Ears: -0.75, TailCurl: -0.45 },
    surprised: { AngleY: 6, zoom: -0.02, Ears: 0.9 }, thinking: { AngleZ: -7 },
  };
  const POSE = {
    idle:      (t) => ({ x: 0.012 * Math.sin(t * 0.17) }),
    watching:  ()  => ({ AngleY: -9, EyeX: 0, EyeY: -0.6, BodyY: 3 }),                               // watching you type
    listening: (t) => ({ AngleZ: 6 + 2 * Math.sin(t * 1.3), AngleY: 3, BodyY: 6, EyeX: 0, EyeY: 0, zoom: 0.07, Ears: 0.48 }),
    thinking:  (t) => ({ AngleX: -12, AngleY: 12, AngleZ: 5 * Math.sin(t * 1.1), BodyZ: 2 * Math.sin(t * 0.8), EyeX: -0.6, EyeY: 0.7 }),
    working:   (t) => ({                                                                             // head down, hands busy
      AngleY: -14, AngleX: 5 * Math.sin(t * 1.3), BodyY: -3, EyeX: 0.5 * Math.sin(t * 1.3), EyeY: -0.8,
      Arms: 3 + 1.2 * Math.sin(t * 19), x: -0.02,
    }),
    asking:    (t) => ({ AngleZ: 10, BodyY: 5, EyeX: 0, EyeY: 0, zoom: 0.05, y: -0.012 * Math.max(0, Math.sin(t * 2.6)) ** 6 }),
    speaking:  (t) => ({                                                                             // bobs along with her voice
      AngleX: 4 * Math.sin(t * 0.9), AngleY: 6 * api.mouth, AngleZ: 3 * Math.sin(t * 1.7),
      BodyZ: 2.5 * Math.sin(t * 2.1), BodyY: 3 * api.mouth, EyeX: 0, EyeY: 0,
    }),
    drowsy:    (t) => {                                                                              // nodding off: sinks, then jerks back up
      const sink = ((t * 0.2) % 1) ** 2;
      return { AngleY: -3 - 17 * sink, AngleZ: 5 * sink, BodyY: -4 * sink, CloseL: 0.4 + 0.6 * sink, CloseR: 0.4 + 0.6 * sink, EyeX: 0, EyeY: -0.4, Ears: -0.35 - 0.3 * sink };
    },
    sleeping:  (t) => {                                                                              // head down, breathing slowly
      const breath = Math.sin(t * 1.1);
      return {
        AngleX: 7, AngleY: -21 + 1.5 * breath, AngleZ: 10, BodyY: -5 + 1.5 * breath, BodyZ: 2,
        CloseL: 1, CloseR: 1, Mouth: 0.1 + 0.05 * breath, EyeX: 0, EyeY: -0.6, y: 0.012 - 0.004 * breath, Ears: -0.7, TailCurl: 0.6,
      };
    },
  };
  const pose = Object.fromEntries(KEYS.map((k) => [k, 0]));
  let gaze = 0;             // 0 = eyes follow the mouse, 1 = eyes follow the pose

  // --------------------------------------------------------- gestures ----
  // Older rigs bundle the three gestures in their Idle group.
  const MOTIONS = {
    wave: [['Wave', 0], ['Idle', 6]], cheer: [['Cheer', 0], ['Idle', 5]],
    shy: [['Shy', 0], ['Idle', 7]], tap: [['TapBody', 0]],
  };
  const impulses = [];
  const impulse = (seconds, shape) => impulses.push({ start: performance.now(), ms: seconds * 1000, shape });
  const swing = (p, cycles) => Math.sin(p * Math.PI * 2 * cycles) * (1 - p);
  const arc = (p) => Math.sin(p * Math.PI);
  const hold = (p, rise = 0.2, fall = 0.3) => Math.min(1, p / rise, (1 - p) / fall);   // up, stay, back down
  const GESTURES = {
    nod:    () => impulse(0.7, (p) => ({ AngleY: -16 * swing(p, 2), BodyY: -3 * swing(p, 2) })),
    shake:  () => impulse(0.9, (p) => ({ AngleX: 18 * swing(p, 2.5), BodyX: 4 * swing(p, 2.5) })),
    bounce: () => impulse(0.8, (p) => ({ y: -0.035 * Math.abs(Math.sin(p * Math.PI * 2)) * (1 - p * 0.6), AngleY: 5 * arc(p) })),
    lean:   () => impulse(1.5, (p) => ({ zoom: 0.1 * arc(p), BodyY: 8 * arc(p), AngleZ: 6 * arc(p) })),
    flinch: () => impulse(0.5, (p) => ({ zoom: -0.05 * arc(p), y: -0.025 * arc(p), AngleY: 8 * arc(p) })),
    droop:  () => impulse(1.6, (p) => ({ AngleY: -10 * arc(p), y: 0.015 * arc(p) })),
    wink:   () => impulse(rig.wink ? 1.5 : 0.9, (p) => ({ [rig.wink === 'R' ? 'CloseR' : 'CloseL']: hold(p), Heart: hold(p), Smile: 0.7 * hold(p), Cheek: 0.6 * hold(p), AngleZ: 7 * arc(p), AngleX: 4 * arc(p) })),
    dance:  () => impulse(4.2, (p) => {                    // sways side to side, hopping on the beat
      const on = hold(p, 0.12, 0.15), sway = Math.sin(p * Math.PI * 8) * on;
      return {
        BodyX: 9 * sway, BodyZ: 7 * sway, AngleX: 8 * sway, AngleZ: -10 * sway, x: 0.02 * sway,
        y: -0.022 * Math.abs(sway), ArmL: 6 * Math.max(0, sway), ArmR: 6 * Math.max(0, -sway), Smile: 0.8 * on,
      };
    }),
    yawn:   () => impulse(2.6, (p) => {
      const wide = hold(p, 0.3, 0.35);
      return { Mouth: 0.9 * wide, CloseL: 0.9 * wide, CloseR: 0.9 * wide, AngleY: 9 * arc(p), BodyY: 3 * arc(p) };
    }),
    wake:   () => impulse(1.2, (p) => {                    // starts awake, shakes it off, blinks
      const blink = Math.abs(Math.sin(p * Math.PI * 2)) * (1 - p);
      return { y: -0.02 * arc(Math.min(1, p * 3)), AngleY: 8 * arc(p), AngleX: 9 * swing(p, 2), CloseL: blink, CloseR: blink };
    }),
    // Heard as well as seen: her voice makes the sound (SOUNDS in app/voice.py).
    laugh:  () => impulse(2.1, (p) => {                    // head back, eyes shut, shaking with it
      const on = hold(p, 0.1, 0.3), ha = Math.abs(Math.sin(p * Math.PI * 9));
      return {
        Smile: on, Cheek: 0.8 * on, CloseL: on, CloseR: on, Mouth: (0.35 + 0.5 * ha) * on, AngleY: (9 + 4 * ha) * on,
        AngleZ: 5 * Math.sin(p * Math.PI * 3) * on, BodyY: (2 + 3 * ha) * on, y: -0.012 * ha * on, Arms: 2 * ha * on, Ears: 0.4 * on, TailCurl: 0.5 * on,
      };
    }),
    giggle: () => impulse(1.5, (p) => {                    // ducks her head and shakes a little
      const on = hold(p, 0.15, 0.3), hee = Math.abs(Math.sin(p * Math.PI * 8));
      return {
        Smile: on, Cheek: on, CloseL: 0.9 * on, CloseR: 0.9 * on, Mouth: (0.12 + 0.22 * hee) * on, AngleY: (-7 + 2 * hee) * on,
        AngleZ: 8 * on, BodyZ: 2.5 * on, y: -0.005 * hee * on, Ears: 0.25 * on,
      };
    }),
    sigh:   () => impulse(2.3, (p) => {                    // breathes in, then sinks as it goes out
      const up = arc(Math.min(1, p / 0.35)), out = p < 0.3 ? 0 : arc((p - 0.3) / 0.7);
      return {
        AngleY: 5 * up - 11 * out, BodyY: 4 * up - 5 * out, y: -0.008 * up + 0.014 * out, AngleZ: -4 * out,
        Mouth: 0.1 * up + 0.28 * out, CloseL: 0.6 * out, CloseR: 0.6 * out, Ears: -0.5 * out, TailCurl: -0.3 * out,
      };
    }),
    gasp:   () => impulse(1.1, (p) => {                    // starts back with her mouth open
      const on = hold(p, 0.08, 0.45);
      return { Mouth: 0.75 * on, zoom: -0.045 * on, y: -0.018 * arc(Math.min(1, p * 2.5)), AngleY: 8 * on, BodyY: -3 * on, Arms: 2 * on, Ears: 0.8 * on };
    }),
    wave:   () => playMotion('wave'),
    cheer:  () => { playMotion('cheer'); GESTURES.bounce(); },
    shy:    () => playMotion('shy'),
    // Being touched. side is -1 for the left of the screen, 1 for the right.
    pat:    () => impulse(0.55, (p) => ({ AngleY: -11 * arc(p), BodyY: -3 * arc(p), y: 0.01 * arc(p), Ears: -0.5 * arc(p), TailCurl: 0.4 * arc(p) })),
    boop:   () => impulse(0.7, (p) => ({ AngleY: 9 * arc(p), zoom: -0.035 * arc(p), AngleX: 5 * swing(p, 3), Ears: 0.75 * arc(p) })),
    nudge:  (side = 1) => impulse(0.8, (p) => ({ AngleZ: -11 * side * arc(p), AngleX: -9 * side * arc(p), BodyX: -3 * side * arc(p), x: -0.008 * side * arc(p) })),   // pushed away from a poke
    tug:    (side = 1) => impulse(0.9, (p) => ({ AngleZ: 13 * side * swing(p, 1.5), BodyZ: 4 * side * swing(p, 1.5), x: 0.01 * side * arc(p) })),                     // pulled toward a tug
    poke:   () => { playMotion('tap'); GESTURES.flinch(); },
  };
  const REACTION = { happy: 'bounce', surprised: 'flinch', angry: 'lean', sad: 'droop' };

  // ------------------------------------------------------------ touch ----
  // What each touch does to her: [face, how long she holds it, gesture, what floats up].
  const TOUCH = {
    pat:    ['pet', 1100, 'pat', '♥'],
    boop:   ['boop', 1300, 'boop', '✦'],
    cheek:  ['cheek', 1400, 'nudge', '✦'],
    hair:   ['tug', 1200, 'tug', '💦'],
    poke:   ['poke', 1500, 'poke', ''],
    pester: ['pout', 2600, 'shake', '💢'],      // poked once too often
  };
  const PESTER = { pokes: 4, withinMs: 6000 };
  const pet = { until: 0, level: 0, sway: 0, swayGoal: 0, run: 0, turns: [], last: null, heart: 0 };
  let zones = null, press = null, pokes = [], sulking = 0;

  let model = null, stage = null, canvas = null, base = null, emotion = 'neutral';
  let lastFrame = 0;
  let preview = null;       // set by the ?emotion / ?activity / ?gesture preview links
  let doing = 'idle';       // the activity she was in last frame
  let idleGroup = null;     // the rig's idle motions, set aside while she rests
  let foxRig = false;       // has a tail, which needs room beside her
  let hasEars = false, hasHeart = false;
  // What a model says about itself under "Nova" in its .model3.json, all optional:
  //   frame  [left, top, right, bottom], the part of its canvas (0..1) that fills the stage, standing on the
  //          stage's bottom edge: for a rig drawn from the waist up. Without it she is framed as a full body.
  //   wink   'R' for a rig whose own wink is with her right eye
  //   swing  true: her gestures and poses move her hair too (see swingWithPose)
  let rig = {};
  const SWING = { ParamAngleX: 'AngleX', ParamAngleY: 'AngleY', ParamAngleZ: 'AngleZ', ParamBodyAngleX: 'BodyX', ParamBodyAngleZ: 'BodyZ' };
  let carried = null;       // the pose of the last frame, for swingWithPose
  let pixi = null, drawing = true;   // drawing: false while she is out of sight (see setVisible)
  let fitter = null, healing = null; // what watches the stage's size; the timer of a rebuild that is due
  let hiddenAt = 0;                  // when she last went out of sight (see setVisible)

  function playMotion(name) {
    const clips = model?.internalModel.motionManager.definitions;
    const motion = MOTIONS[name].find(([group, index]) => clips?.[group]?.[index]);
    if (motion) model.motion(...motion, PIXI.live2d.MotionPriority.FORCE);
  }

  // Which parts of the drawing are her head, nose and loose hair. Found by the
  // standard Cubism part names; a rig without them can still be poked.
  function findZones() {
    const { parts, drawables } = model.internalModel.coreModel.getModel();
    const under = (i, name) => {
      for (let p = drawables.parentPartIndices?.[i] ?? -1; p >= 0; p = parts.parentIndices?.[p] ?? -1) if (parts.ids[p] === name) return true;
      return false;
    };
    const pick = (...names) => [...drawables.ids.keys()].filter((i) => names.some((n) => under(i, n)));
    const head = pick('PartFace', 'PartHairFront');
    const width = head.length ? box(head).w : 0;
    // Hair she can be tugged by: the narrow hanging pieces, not the mass behind her head.
    const hair = pick('PartHairSide', 'PartHairBack').filter((i) => box([i]).w < width * 0.6);
    return { head, ears: pick('PartFoxEars'), nose: pick('PartNose'), hair, body: pick('PartBody', 'PartNeck', 'PartArmA', 'PartArmB', 'PartFoxTail') };
  }

  function onMesh(i, p) {                 // is the point on this drawable, not just in its bounds?
    const core = model.internalModel.coreModel;
    if (core.getDrawableOpacity(i) < 0.05) return false;
    const v = model.internalModel.getDrawableVertices(i), corners = core.getDrawableVertexIndices(i);
    const side = (a, b) => (p.x - v[b * 2]) * (v[a * 2 + 1] - v[b * 2 + 1]) - (v[a * 2] - v[b * 2]) * (p.y - v[b * 2 + 1]);
    for (let k = 0; k < corners.length; k += 3) {
      const [a, b, c] = [corners[k], corners[k + 1], corners[k + 2]];
      const d1 = side(a, b), d2 = side(b, c), d3 = side(c, a);
      if (!((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0))) return true;
    }
    return false;
  }

  function box(indices) {                 // bounds of some drawables, in model pixels
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const i of indices) {
      const v = model.internalModel.getDrawableVertices(i);
      for (let k = 0; k < v.length; k += 2) {
        x0 = Math.min(x0, v[k]); x1 = Math.max(x1, v[k]);
        y0 = Math.min(y0, v[k + 1]); y1 = Math.max(y1, v[k + 1]);
      }
    }
    return { x0, y0, x1, y1, w: x1 - x0, h: y1 - y0, cx: (x0 + x1) / 2, cy: (y0 + y1) / 2 };
  }

  // What is under the mouse: { name, side, dx (-1..1 across her head), size (her
  // head's width on screen) }, or null. Measured live, so it follows her head.
  function zoneAt(e) {
    const rect = canvas.getBoundingClientRect();
    const at = [e.clientX - rect.left, e.clientY - rect.top];
    const p = model.toModelPosition(new PIXI.Point(...at));
    zones ||= findZones();
    if (zones.head.length) {
      const head = box(zones.head);
      const dx = (p.x - head.cx) / (head.w / 2), v = (p.y - head.y0) / head.h;
      const zone = (name) => ({ name, side: dx < 0 ? -1 : 1, dx, size: head.w * model.scale.x });
      if (zones.ears.some((i) => onMesh(i, p)) && v < 0.3) return zone('pat');
      if (Math.abs(dx) <= 1 && v > -0.08 && v < 0.97) {
        if (v < 0.45) return zone('pat');                         // hair and forehead, above her eyes
        const nose = zones.nose.length && box(zones.nose);
        if (nose && Math.hypot(p.x - nose.cx, p.y - nose.cy) < head.w * 0.09) return zone('boop');
        return zone('cheek');
      }
      const pad = head.w * 0.05;          // the strands are thin and they swing
      for (const i of zones.hair) {
        const b = box([i]);
        if (p.x >= b.x0 - pad && p.x <= b.x1 + pad && p.y >= b.y0 - pad && p.y <= b.y1 + pad) return zone('hair');
      }
    }
    const onBody = zones.body.length ? zones.body.some((i) => onMesh(i, p)) : model.hitTest(...at).length;
    return onBody ? { name: 'poke', side: 1, dx: 0, size: 0 } : null;
  }

  // Something floats up from where she was touched.
  function puff(glyph, e) {
    if (!glyph) return;
    const rect = stage.getBoundingClientRect();
    const el = Object.assign(document.createElement('span'), { className: 'puff', textContent: glyph });
    el.style.left = `${e.clientX - rect.left + (Math.random() - 0.5) * 30}px`;
    el.style.top = `${e.clientY - rect.top - 8}px`;
    el.addEventListener('animationend', () => el.remove());
    stage.append(el);
  }

  // A single touch: a click on her head, nose, cheek, hair or body.
  function react(kind, side = 1, e = null) {
    const now = performance.now();
    if (kind === 'poke') {
      if (now < sulking) return;          // she is ignoring you
      pokes = pokes.filter((t) => now - t < PESTER.withinMs).concat(now);
      if (pokes.length >= PESTER.pokes) { kind = 'pester'; pokes = []; }
    }
    if (!TOUCH[kind]) return;
    const [look, ms, gesture, glyph] = TOUCH[kind];
    if (kind === 'pester') sulking = now + ms;
    // A poked cheek shuts the eye on that side. Her left eye is on the right of the screen.
    pull(kind === 'cheek' ? { ...TOUCHED.cheek, [side < 0 ? 'winkR' : 'winkL']: 1 } : TOUCHED[look], ms);
    GESTURES[gesture](side);
    if (e) puff(glyph, e);
    api.onTouch(kind);
  }

  // Petting: the mouse rubbing back and forth over her head, or dragging across it.
  function stroke(zone, e) {
    const now = performance.now();
    if (now >= pet.until) api.onTouch('pat');
    pet.until = now + 650;
    pet.swayGoal = Math.max(-1, Math.min(1, zone.dx));
    pull(TOUCHED.pet, 1300);
    if (press) press.petted = true;
    if (now - pet.heart > 320) { pet.heart = now; puff('♥', e); }
  }

  function onPointerMove(e) {
    const zone = zoneAt(e), now = performance.now();
    canvas.dataset.zone = zone ? (zone.name === 'pat' && now < pet.until ? 'petting' : zone.name) : '';
    if (zone?.name !== 'pat') { pet.last = null; pet.run = 0; pet.turns = []; return; }
    if (pet.last !== null) {
      // Passing over her head is not a pat. It takes a rub, which is the mouse
      // turning around twice in a moment, or a drag with the button held.
      const dx = e.clientX - pet.last;
      if (dx * pet.run < 0 && Math.abs(dx) >= 2) {
        if (Math.abs(pet.run) > zone.size * 0.12) pet.turns.push(now);
        pet.run = 0;
      }
      pet.run += dx;
      pet.turns = pet.turns.filter((at) => now - at < 2200);
      const dragged = press && Math.hypot(e.clientX - press.x, e.clientY - press.y) > zone.size * 0.15;
      if (now < pet.until || pet.turns.length >= 2 || dragged) stroke(zone, e);
    }
    pet.last = e.clientX;
  }

  function onPointerDown(e) {
    const zone = zoneAt(e);
    press = zone && { zone, x: e.clientX, y: e.clientY, petted: false };
  }

  function onPointerUp(e) {
    const clicked = press && !press.petted && Math.hypot(e.clientX - press.x, e.clientY - press.y) < 10;
    if (clicked) react(press.zone.name, press.zone.side, e);
    press = null;
  }

  // Resting stills her: the rig's idle motions (which include waving about)
  // stop being picked, leaving only her breathing, and she stops facing the mouse.
  function rest(on) {
    const motions = model.internalModel.motionManager;
    if (on) {
      idleGroup = motions.groups.idle;
      motions.groups.idle = undefined;
      model.internalModel.focusController.focus(0, 0);
    } else {
      motions.groups.idle = idleGroup;
    }
  }

  // The library works out hair and cloth before update() lays the pose and gestures on, so a nod or a
  // dance left them hanging still. Here they are worked out with the last frame's pose in place.
  function swingWithPose(physics) {
    const evaluate = physics.evaluate.bind(physics);
    physics.evaluate = (core, seconds) => {
      if (!carried) return evaluate(core, seconds);
      const ids = Object.keys(SWING), kept = ids.map((id) => core.getParameterValueById(id));
      for (const id of ids) core.addParameterValueById(id, carried[SWING[id]]);
      evaluate(core, seconds);
      ids.forEach((id, i) => core.setParameterValueById(id, kept[i]));
    };
  }

  function update() {
    const core = model.internalModel.coreModel;
    const now = performance.now();
    const t = now / 1000;
    // Easing that behaves the same at any frame rate; previews jump straight to the pose.
    const dt = Math.min(0.1, (now - lastFrame) / 1000);
    lastFrame = now;
    const ease = (rate) => (preview ? 1 : 1 - Math.exp(-dt * rate));

    // Face: ease toward the current emotion, or the face a touch just gave her.
    const isTouched = now < touched.until;
    const feeling = isTouched ? touched.look : FACE[emotion];
    for (const id of FACE_IDS) {
      const goal = feeling[id] ?? REST[id] ?? 0;
      face[id] += (goal - face[id]) * ease(isTouched ? 14 : 8);
      if (!(id in REST) && Math.abs(face[id]) > 0.01) core.setParameterValueById(id, face[id]);
    }

    // Activity: notice her drifting off and coming back.
    const was = doing;
    doing = api.activity() in POSE ? api.activity() : 'idle';
    const resting = (a) => a === 'drowsy' || a === 'sleeping';
    if (doing !== was) {
      if (resting(doing) !== resting(was)) rest(resting(doing));
      if (doing === 'drowsy' && !resting(was)) GESTURES.yawn();
      if (was === 'sleeping' && !resting(doing)) GESTURES.wake();
    }

    // Pose: activity plus mood, eased so she glides between them.
    const stance = POSE[doing](t);
    const mood = MOOD[emotion];
    for (const k of KEYS) pose[k] += ((stance[k] || 0) + (mood[k] || 0) - pose[k]) * ease(5);
    gaze += (('EyeX' in stance || 'EyeX' in mood ? 1 : 0) - gaze) * ease(7);

    // Gestures ride on top, unsmoothed, so they stay snappy.
    const out = { ...pose };
    for (let i = impulses.length - 1; i >= 0; i--) {
      const p = preview?.freeze ?? (now - impulses[i].start) / impulses[i].ms;
      if (p >= 1) { impulses.splice(i, 1); continue; }
      for (const [k, v] of Object.entries(impulses[i].shape(p))) out[k] += v;
    }

    // Being petted: her head sinks under the hand and leans along with it.
    const petting = now < pet.until;
    pet.level += ((petting ? 1 : 0) - pet.level) * ease(petting ? 10 : 4);
    pet.sway += ((petting ? pet.swayGoal : 0) - pet.sway) * ease(9);
    out.AngleY -= 9 * pet.level;
    out.BodyY -= 2 * pet.level;
    out.y += 0.008 * pet.level;
    out.AngleX += 8 * pet.sway * pet.level;
    out.AngleZ += (10 * pet.sway + 1.5 * Math.sin(t * 7)) * pet.level;
    out.BodyZ += 3 * pet.sway * pet.level;

    carried = out;
    core.addParameterValueById('ParamAngleX', out.AngleX);
    core.addParameterValueById('ParamAngleY', out.AngleY);
    core.addParameterValueById('ParamAngleZ', out.AngleZ);
    core.addParameterValueById('ParamBodyAngleX', out.BodyX);
    core.addParameterValueById('ParamBodyAngleY', out.BodyY);
    core.addParameterValueById('ParamBodyAngleZ', out.BodyZ);
    core.addParameterValueById('ParamArmLA', out.Arms + out.ArmL);
    core.addParameterValueById('ParamArmRA', out.Arms + out.ArmR);

    // Face parts of the pose and gestures, laid over the emotion.
    const unit = (v) => Math.min(1, Math.max(0, v));
    core.multiplyParameterValueById('ParamEyeLOpen', face.eyeOpen * (1 - unit(face.winkL + out.CloseL)));
    core.multiplyParameterValueById('ParamEyeROpen', face.eyeOpen * (1 - unit(face.winkR + out.CloseR)));
    core.setParameterValueById('ParamMouthOpenY', Math.max(api.mouth, face.mouthMin, unit(out.Mouth)));
    const smile = unit(out.Smile), cheek = unit(out.Cheek);
    if (smile > 0.01) {
      for (const id of ['ParamEyeLSmile', 'ParamEyeRSmile']) core.setParameterValueById(id, Math.max(face[id], smile));
      core.setParameterValueById('ParamMouthForm', face.ParamMouthForm + (1 - face.ParamMouthForm) * smile);
    }
    if (cheek > 0.01) core.setParameterValueById('ParamCheek', Math.max(face.ParamCheek, cheek));
    if (hasEars) {
      const ears = out.Ears - 0.5 * pet.level;
      core.addParameterValueById('ParamEarL', ears - 0.26 * unit(face.winkL + out.CloseL));
      core.addParameterValueById('ParamEarR', ears - 0.26 * unit(face.winkR + out.CloseR));
    }
    if (hasHeart) core.setParameterValueById('ParamHeart', unit(out.Heart));
    if (foxRig) {
      core.addParameterValueById('ParamTailCurl', out.TailCurl + 0.4 * pet.level);
      core.addParameterValueById('ParamTailSway', 0.55 * pet.level * Math.sin(t * 6));
    }
    if (gaze > 0.01) {
      for (const [id, v] of [['ParamEyeBallX', out.EyeX], ['ParamEyeBallY', out.EyeY]]) {
        const mouse = core.getParameterValueById(id);
        core.setParameterValueById(id, mouse + (v - mouse) * gaze);
      }
    }

    // Move the whole character: zoom around her face, slide and hop.
    const scale = base.scale * (1 + out.zoom);
    model.scale.set(scale);
    model.x = (stage.clientWidth - base.width * scale) / 2 + base.x + out.x * stage.clientWidth;
    model.y = base.y + out.y * stage.clientHeight - out.zoom * base.height * base.scale * (rig.frame ? 0.36 : 0.22);
  }

  const RETRY_MS = [2000, 5000, 10000, 30000];   // waits between attempts; the last one repeats
  const WATCH_MS = 1000;                         // how often keep() looks at her (see there)
  // contextWaitMs: how long a lost graphics context may stay lost before she is built again.
  // calmMs: how long without trouble before she goes back up a level (below).
  // stallMs: how long her page may be painted with none of her frames drawn before she is rebuilt.
  // checkMs: how often a drawn frame is checked for her (shows); blankChecks: how many checks in a
  // row may find nothing of her before she is rebuilt.
  const timing = {
    contextWaitMs: 6000, loadWaitMs: 45000, calmMs: 10 * 60000, calmMostMs: 60 * 60000,
    stallMs: 3000, checkMs: 5000, blankChecks: 3,
  };

  // -------------------------------------------------------- graphics ----
  // How hard she is on the graphics card. Level 0 is her full look. Every time the card takes her
  // drawing surface away, or has none to give, she comes back one level lighter; frames that keep
  // arriving late take the first step too. Left in peace for a while she goes back up.
  //   fps         frames a second she is drawn at, at most (never the 144 of a fast monitor)
  //   resolution  drawing pixels per screen pixel, at most
  //   antialias   smoothed edges: several times the drawing surface in graphics memory
  //   texture     longest edge of her pictures in pixels; 0 = as painted (2048: about 21 MB each
  //               on the card, 5 MB at 1024)
  const LOAD = [
    { fps: 60, resolution: 2, antialias: true, texture: 0 },
    { fps: 30, resolution: 1.5, antialias: true, texture: 0 },
    { fps: 20, resolution: 1, antialias: false, texture: 1024 },
  ];
  // Pixi skips a frame that comes sooner than 1000 / maxFPS ms after the last, with the time cut
  // to whole milliseconds: a cap of exactly 60 on a 60 Hz screen drops every other frame.
  const FPS_SLACK = 1.15;
  const SLOW_SECONDS = 15;           // this long under half her frame rate counts as the card struggling
  let load = 0;                      // her level now
  let built = null;                  // the LOAD entry the body on stage was built with
  let calm = null, calmMs = 0, raisedAt = 0;
  let frames = 0, rate = 0;          // frames drawn since the keeper last looked; frames a second then
  let moved = 0, moving = 0;         // the same for the shared ticker, which moves the rig
  let countedOn = null;              // the shared ticker whose ticks are counted (Pixi may be fetched again)
  let frameError = null;             // the first error a frame threw since she was built
  let check = false, seen = null;    // check: the next frame looks for her; seen: what it found
  let onLevel = () => {};            // told (level, why) at each change

  const resolutionAt = (level) => Math.min(window.devicePixelRatio || 1, LOAD[level].resolution);

  // What can change without building her again: the frame rate and the size of the drawing surface.
  function applyLoad() {
    if (!pixi) return;
    pixi.ticker.maxFPS = LOAD[load].fps * FPS_SLACK;
    const resolution = resolutionAt(load);
    if (pixi.renderer.resolution !== resolution) {
      pixi.renderer.resolution = resolution;
      if (pixi.renderer.plugins.interaction) pixi.renderer.plugins.interaction.resolution = resolution;
      resize();
    }
  }

  function resize() {
    if (!pixi || !stage) return;
    pixi.renderer.resize(Math.max(1, stage.clientWidth), Math.max(1, stage.clientHeight));
    warm();                          // a resized surface is empty until it is drawn on
  }

  // One level lighter, and the calm spell before she goes back up starts over. Trouble soon after
  // going up doubles the next wait, so she does not swing between two levels all day.
  function lighten(why) {
    const soon = raisedAt && performance.now() - raisedAt < timing.calmMs;
    if (soon) calmMs = Math.min((calmMs || timing.calmMs) * 2, timing.calmMostMs);
    else if (!load || !calmMs) calmMs = timing.calmMs;
    if (load < LOAD.length - 1) { load++; onLevel(load, why); applyLoad(); }
    settleLater();
  }

  function settleLater() {
    clearTimeout(calm);
    calm = load ? setTimeout(() => {
      load--;
      raisedAt = performance.now();
      onLevel(load, 'calm again');
      applyLoad();
      // Smoothing and texture size are fixed when she is built: build her again for those.
      if (built && (built.antialias !== LOAD[load].antialias || built.texture !== LOAD[load].texture)) api.rebuild();
      settleLater();
    }, calmMs || timing.calmMs) : null;
  }

  // Her pictures, made smaller before they are sent to the card. Only at the lightest level.
  function shrinkTextures(edge) {
    model.textures = model.textures.map((texture) => {
      const picture = texture.baseTexture.resource?.source;
      const longest = Math.max(texture.width, texture.height);
      if (!edge || !picture || longest <= edge) return texture;
      const small = document.createElement('canvas');
      small.width = Math.round(texture.width * edge / longest);
      small.height = Math.round(texture.height * edge / longest);
      small.getContext('2d').drawImage(picture, 0, 0, small.width, small.height);
      texture.destroy(true);
      return PIXI.Texture.from(small);
    });
  }

  // Is any of her on the frame just drawn? A grid of single pixels across the part of her bounds
  // that is on the stage, read before the frame is shown (the page behind her is see-through, so
  // a pixel of her has some alpha). Her pictures can go from the graphics card with the context
  // left alive: she was then drawn as nothing, and nothing noticed. Off the stage counts as not there.
  function shows(renderer) {
    if (!model) return true;
    try {
      const gl = renderer.gl, res = renderer.resolution, W = renderer.view.width, H = renderer.view.height;
      const b = model.getBounds();
      const x0 = Math.max(0, b.x * res), x1 = Math.min(W, (b.x + b.width) * res);
      const y0 = Math.max(0, b.y * res), y1 = Math.min(H, (b.y + b.height) * res);
      if (!(x1 - x0 >= 4 && y1 - y0 >= 4)) return false;
      const bound = gl.getParameter(gl.FRAMEBUFFER_BINDING), pixel = new Uint8Array(4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      try {
        for (let i = 1; i < 6; i++) {
          for (let j = 1; j < 6; j++) {
            gl.readPixels(Math.floor(x0 + (x1 - x0) * i / 6), Math.floor(H - (y0 + (y1 - y0) * j / 6)), 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
            if (pixel[3]) return true;
          }
        }
      } finally {
        gl.bindFramebuffer(gl.FRAMEBUFFER, bound);
      }
      return gl.isContextLost();     // a lost context reads as empty: that is the keeper's other check
    } catch {
      return true;                   // could not tell
    }
  }

  // What PIXI.Application would set up, by hand. Application first asks Pixi whether WebGL works,
  // and Pixi keeps the first answer for the life of the page: a "no" while the graphics card had
  // no context to give made every later attempt fail without trying. A renderer made directly
  // asks the browser each time.
  function makeStage(view, want) {
    const renderer = new PIXI.Renderer({
      view, width: Math.max(1, stage.clientWidth), height: Math.max(1, stage.clientHeight),
      backgroundAlpha: 0, antialias: want.antialias, autoDensity: true, resolution: resolutionAt(load),
    });
    const root = new PIXI.Container(), ticker = new PIXI.Ticker();
    // Pixi asks for the next frame only after this one is drawn: a frame that threw used to end
    // her drawing for good, with her graphics context alive and nothing to say so.
    ticker.add(() => {
      try { renderer.render(root); frames++; } catch (e) { frameError ||= e; return; }
      if (check) { check = false; seen = shows(renderer); }
    }, null, PIXI.UPDATE_PRIORITY.LOW);
    return {
      renderer, ticker, stage: root,
      destroy() {
        ticker.destroy();
        root.destroy({ children: true, texture: true, baseTexture: true });
        renderer.destroy(false);
      },
    };
  }

  // The libraries she is drawn with. One that did not arrive with the page (the server was
  // restarting) is asked for again; before, every attempt failed on the same missing script.
  const LIBRARIES = [
    ['vendor/live2dcubismcore.min.js', () => window.Live2DCubismCore],
    ['vendor/pixi.min.js', () => window.PIXI],
    ['vendor/cubism4.min.js', () => window.PIXI?.live2d],
  ];
  async function libraries() {
    for (const [src, there] of LIBRARIES) {
      if (there()) continue;
      await new Promise((ok, no) => {
        const script = Object.assign(document.createElement('script'), { src: `${src}?again=${Date.now()}` });
        script.onload = ok;
        script.onerror = () => { script.remove(); no(new Error(`${src} did not arrive`)); };
        document.head.append(script);
      });
      if (!there()) throw new Error(`${src} did not load`);
    }
  }

  function run() {
    for (const ticker of [pixi.ticker, PIXI.Ticker.shared]) { if (drawing) ticker.start(); else ticker.stop(); }
  }

  // Draw her once as soon as she is built, even out of sight. The first frame is the one that sends
  // her textures to the graphics card and builds the shaders; left for the moment she is shown (the
  // Market Wall loads her page behind the charts, and again every few hours), it held her back then.
  function warm() {
    try { pixi.renderer.render(pixi.stage); } catch { /* the next frame does it instead */ }
  }

  // Clear away what is left of her before building her again. The canvas is replaced:
  // one whose context was lost or given up cannot be drawn on again.
  function discard() {
    fitter?.disconnect();
    try { model?.destroy(); } catch { /* half built */ }
    try { pixi?.destroy(); } catch { /* half built */ }
    try { PIXI.utils.clearTextureCache(); } catch { /* Pixi itself never arrived */ }   // a picture that failed is remembered as failed otherwise
    model = pixi = fitter = zones = press = built = frameError = seen = null;
    check = false;
    doing = 'idle';
    const old = document.getElementById('avatar');
    const fresh = old.cloneNode(false);
    fresh.removeAttribute('width'); fresh.removeAttribute('height'); fresh.removeAttribute('style');
    old.replaceWith(fresh);
  }

  const api = {
    mouth: 0,                       // 0..1 lip-sync level, set by app.js every frame
    activity: () => 'idle',         // replaced by app.js
    onTouch: () => {},              // replaced by app.js; called with pat, boop, cheek, hair, poke or pester
    emotions: Object.keys(FACE),

    setEmotion(next) {
      if (!preview && performance.now() >= pet.until) touched.until = 0;   // a new feeling ends the touched face
      if (!(next in FACE) || next === emotion) return;
      emotion = next;
      if (REACTION[next]) api.gesture(REACTION[next]);
    },

    gesture(name) {
      if (model && GESTURES[name]) GESTURES[name]();
    },

    // Inside the Market Wall she is usually hidden behind the charts. Nothing is drawn or animated
    // while she cannot be seen: her page was redrawing her 60 times a second there, around the clock.
    // Pixi's own ticker draws; the shared one moves the Live2D rig. Both pick up where they were.
    setVisible(shown) {
      if (shown === drawing) return;
      drawing = shown;
      if (!shown) { hiddenAt = performance.now(); return pixi && run(); }
      if (!pixi) return;
      run();
      // How long until she is really on screen: the second frame starts once the first has been shown.
      const asked = performance.now(), away = asked - hiddenAt;
      pixi.ticker.addOnce(() => requestAnimationFrame(() => api.onShown(performance.now() - asked, away)));
    },
    onShown: () => {},              // replaced by app.js; called with (ms to appear, ms she was hidden)

    // Keeps her on stage. One file that did not arrive (the server restarting, say) or a graphics
    // context the browser took away used to leave the room empty until the page was reloaded by
    // hand. Now she is built again, on a fresh canvas, until she is there. onProblem(text, tries)
    // hears of each failure, onBack(tries) of her return, and onLoad(level, why) of each change in
    // how hard she is on the graphics card (LOAD above).
    //
    // She is looked at once a second rather than waited on for a 'webglcontextlost' event: a
    // context that went while she was still loading (the card struggling on) fired it before
    // anything listened, and she stayed gone. A context the browser gives back within
    // contextWaitMs needs nothing: Pixi and the Live2D renderer set themselves up on it again.
    async keep(url, onProblem = () => {}, onBack = () => {}, onLoad = () => {}) {
      let tries = 0, turn = 0, up = false, lostSince = 0, slowFor = 0, looked = performance.now();
      // painted: the page itself got a frame since the last look (not so behind the Market Wall's
      // charts, nor in a hidden window). stalledFor: ms her page was painted without her.
      // blank: checks in a row that found nothing of her. sawHer: a check found her since she was built.
      let painted = 0, stalledFor = 0, blank = 0, sinceCheck = Infinity, sawHer = false;
      onLevel = onLoad;
      const again = (why, card = false) => {
        if (healing) return;
        turn++;                             // an attempt still under way is given up on
        up = false;
        if (card) lighten(why);             // the graphics card's doing: come back lighter
        onProblem(why, ++tries);
        healing = setTimeout(attempt, RETRY_MS[Math.min(tries, RETRY_MS.length) - 1]);
      };
      const attempt = async () => {
        clearTimeout(healing);
        healing = null;
        const mine = ++turn;
        stalledFor = blank = 0; sinceCheck = Infinity; sawHer = false;
        try {
          if (pixi || tries) discard();
          await libraries();
          let late;
          const loading = api.load(url);
          loading.catch(() => {});          // if it fails after the wait below, that has been dealt with
          await Promise.race([loading, new Promise((_, no) => { late = setTimeout(() => no(new Error('no answer')), timing.loadWaitMs); })])
            .finally(() => clearTimeout(late));
        } catch (e) {
          if (mine !== turn) return;        // started over meanwhile
          const text = String(e?.message || e);
          return again(`could not be loaded: ${text}`, /webgl|context/i.test(text));
        }
        if (mine === turn) up = true;       // built; look() says she is back once her context is seen alive
      };
      // Her full look again after a calm spell (settleLater): built anew, with nothing to report.
      api.rebuild = () => { if (!healing && up) { up = false; attempt(); } };
      const look = () => {
        const now = performance.now(), seconds = (now - looked) / 1000;
        looked = now;
        const drew = frames, rig = moved, page = painted;
        rate = drew / Math.max(seconds, 0.001);
        moving = rig / Math.max(seconds, 0.001);
        frames = moved = painted = 0;
        requestAnimationFrame(() => { painted++; });
        if (!up || healing || !pixi) return;
        if (pixi.renderer.gl.isContextLost()) {
          lostSince ||= now;
          if (now - lostSince >= timing.contextWaitMs) { lostSince = 0; again('lost the graphics context', true); }
          return;
        }
        lostSince = 0;
        // Out of sight she is not drawn on purpose; the checks below are for when she should be seen.
        const watched = drawing && !document.hidden && page > 0;
        if (watched && !drew) {
          stalledFor += seconds * 1000;
          if (stalledFor >= timing.stallMs) {
            return again(`stopped drawing${frameError ? `: ${String(frameError.message || frameError).slice(0, 120)}` : ''}`);
          }
        } else stalledFor = 0;
        // The ticker that moves her rig stops the same way when one of its listeners throws: she froze.
        if (watched && drew && !rig) { PIXI.Ticker.shared.stop(); PIXI.Ticker.shared.start(); }
        if (seen !== null) {
          if (seen) { blank = 0; sawHer = true; } else blank++;
          seen = null;
          if (blank >= timing.blankChecks) return again('was drawn blank', true);
        }
        if (watched && drew && (sinceCheck += seconds * 1000) >= timing.checkMs) { sinceCheck = 0; check = true; }
        // Back once she is seen on the frame; out of sight, once her context is alive.
        if (tries && (sawHer || !watched)) { onBack(tries); tries = 0; }
        // Frames that keep coming late while she is on show: the first step down, no further.
        // Next to none at all means the browser is not showing the page, which is not the card.
        const late = drawing && !document.hidden && rate >= 5 && rate < LOAD[load].fps / 2;
        slowFor = late ? slowFor + seconds : 0;
        if (slowFor >= SLOW_SECONDS && load === 0) { slowFor = 0; lighten('frames kept arriving late'); }
      };
      setInterval(look, WATCH_MS);
      await attempt();
    },
    rebuild: () => {},              // replaced by keep()
    timing,

    // How she is being drawn now: { level, fps, resolution, antialias, texture, drawing }. texture
    // is the longest edge of her pictures as sent to the card, drawing the frames a second just now.
    quality() {
      const edge = model ? Math.max(...model.textures.map((t) => Math.max(t.width, t.height))) : 0;
      return {
        level: load, fps: LOAD[load].fps, resolution: pixi?.renderer.resolution ?? 0,
        antialias: built ? built.antialias : LOAD[load].antialias, texture: edge, drawing: Math.round(rate),
        moving: Math.round(moving),
      };
    },

    async load(url) {
      stage = document.getElementById('stage');
      canvas = document.getElementById('avatar');
      const want = LOAD[load];
      pixi = makeStage(canvas, want);
      pixi.ticker.maxFPS = want.fps * FPS_SLACK;
      const source = url || DEFAULT_MODEL;
      const mine = pixi;
      const loaded = await PIXI.live2d.Live2DModel.from(source);
      if (mine !== pixi) { loaded.destroy(); throw new Error('given up on'); }   // keep() has started over
      model = loaded;
      built = want;
      shrinkTextures(want.texture);
      const parameters = model.internalModel.coreModel.getModel().parameters.ids;
      const has = (...ids) => ids.every((id) => parameters.includes(id));
      hasEars = has('ParamEarL', 'ParamEarR');
      hasHeart = has('ParamHeart');
      foxRig = hasEars && has('ParamTailCurl', 'ParamTailSway');
      rig = model.internalModel.settings.json?.Nova || {};
      carried = null;
      if (rig.swing && model.internalModel.physics) swingWithPose(model.internalModel.physics);
      pixi.stage.addChild(model);
      const { width, height } = model;      // natural size before scaling
      const fit = () => {
        if (rig.frame) {
          const [left, top, right, bottom] = rig.frame;
          const scale = Math.min(stage.clientHeight / ((bottom - top) * height), stage.clientWidth / ((right - left) * width));
          base = { scale, width, height, x: (0.5 - (left + right) / 2) * width * scale, y: stage.clientHeight - bottom * height * scale };
          return;
        }
        // Frame her from the waist up, shrinking to fit a narrow window.
        const byHeight = stage.clientHeight * 1.9 / height;
        const byWidth = stage.clientWidth * (foxRig ? 1.17 : 1.3) / width;
        // Make room for her tail on the right and her ear tips above on portrait stages.
        const narrow = foxRig && byHeight > 0 ? Math.max(0, 1 - byWidth / byHeight) : 0;
        base = {
          scale: Math.min(byHeight, byWidth), width, height,
          x: -stage.clientWidth * 0.23 * narrow, y: stage.clientHeight * (0.075 * narrow - 0.03),
        };
      };
      fit();
      fitter = new ResizeObserver(() => { resize(); fit(); });
      fitter.observe(stage);
      // An error in one update must not stop the shared ticker, which moves her (see keep).
      model.internalModel.on('beforeModelUpdate', () => { try { update(); } catch (e) { frameError ||= e; } });
      if (countedOn !== PIXI.Ticker.shared) { countedOn = PIXI.Ticker.shared; countedOn.add(() => { moved++; }); }
      warm();
      run();                                // she may have gone out of sight while she loaded
      canvas.addEventListener('pointermove', onPointerMove);
      canvas.addEventListener('pointerdown', onPointerDown);
      canvas.addEventListener('pointerup', onPointerUp);
      canvas.addEventListener('pointerleave', () => { press = pet.last = null; canvas.dataset.zone = ''; });

      // Preview links: ?emotion=smug  ?activity=sleeping  ?gesture=wink&freeze=0.3
      // ?touch=boop  ?touch=petting  (freeze holds a gesture at that fraction of
      // its length).
      const query = new URLSearchParams(location.search);
      if (['emotion', 'activity', 'gesture', 'touch'].some((k) => query.get(k))) {
        preview = { freeze: query.get('freeze') ? Number(query.get('freeze')) : undefined };
        if (query.get('emotion')) api.setEmotion(query.get('emotion'));
        if (query.get('activity')) Object.defineProperty(api, 'activity', { value: () => query.get('activity') });
        if (query.get('gesture')) api.gesture(query.get('gesture'));
        if (query.get('touch') === 'petting') { pet.until = Infinity; pet.swayGoal = 0.6; pull(TOUCHED.pet, Infinity); }
        else if (query.get('touch')) { react(query.get('touch'), Number(query.get('side')) || 1); touched.until = Infinity; }
      }
    },
  };
  return api;
})();
