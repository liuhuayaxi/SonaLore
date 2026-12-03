// Dialogs open out of the control that opened them and close back into it.
// close() keeps its contract for callers: `open` reads false at once and the
// "close" event fires when the exit has finished. Changes in direction start
// at the current frame.
const reduced = matchMedia("(prefers-reduced-motion: reduce)");
const proto = HTMLDialogElement.prototype;
const nativeClose = proto.close;
const openDesc = Object.getOwnPropertyDescriptor(proto, "open");
const exits = new WeakMap();
const motions = new WeakMap();
const openers = new WeakMap();
const ENTER = "cubic-bezier(.22,1,.36,1)", LEAVE = "cubic-bezier(.4,0,.9,.6)";
const AI_SLIDE = { duration: 320, easing: "ease-in-out", fill: "both" };
let activator = null;

document.documentElement.classList.add("sn-dialog-motion");
const remember = (node) => { activator = node?.closest?.("button,a,summary,[role=button],[tabindex]") || null; };
document.addEventListener("pointerdown", (e) => remember(e.target), true);
document.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") remember(document.activeElement); }, true);

const side = (d) => d.matches(".ai-drawer,.drawer") ? "x" : d.matches(".annot-sheet,.ai-share-dialog,.login-dialog") && innerWidth <= 760 ? "y" : "";
const solid = (d) => d.matches("#search-dialog,.ai-drawer");
const visible = (node) => {
  if (!node?.isConnected) return null;
  const r = node.getBoundingClientRect();
  return r.width && r.height && r.bottom > 0 && r.top < innerHeight ? r : null;
};
function origin(d) {
  const r = visible(openers.get(d));
  if (!r) return "50% 50%";
  const b = d.getBoundingClientRect();
  return `${Math.round(r.left + r.width / 2 - b.left)}px ${Math.round(r.top + r.height / 2 - b.top)}px`;
}
function frames(d) {
  const axis = side(d);
  if (axis === "x") return [{ opacity: solid(d) ? 1 : 0, transform: "translateX(28px)" }, { opacity: 1, transform: "none" }];
  if (axis === "y") return [{ opacity: 0, transform: "translateY(32px)" }, { opacity: 1, transform: "none" }];
  const o = origin(d), from = openers.has(d) && o !== "50% 50%";
  return [
    { opacity: solid(d) ? 1 : 0, transform: from ? "scale(.86)" : "translateY(8px) scale(.975)", transformOrigin: o },
    { opacity: 1, transform: "none", transformOrigin: o },
  ];
}
// A dialog that stands in for a page (data-page="true") opens and closes like one.
const animated = (d) => !reduced.matches && !document.hidden && d?.dataset.page !== "true";

function playAIDrawer(d, leaving = false) {
  let animations = motions.get(d);
  if (!animations?.some(animation => animation.currentTime !== null)) {
    animations = [d.animate([
      { "--ai-panel-opacity": "0", transform: "translateX(32px)" },
      { "--ai-panel-opacity": "1", transform: "none" },
    ], AI_SLIDE)];
    motions.set(d, animations);
    if (leaving) for (const animation of animations) animation.currentTime = AI_SLIDE.duration;
  }
  for (const animation of animations)
    if ((animation.playbackRate < 0) !== leaving) animation.reverse();
  return animations;
}

function visual(d) {
  const style = getComputedStyle(d);
  return { opacity: style.opacity, transform: style.transform, transformOrigin: style.transformOrigin };
}

function play(d, keyframes, { leaving = false, backdropFrom }) {
  motions.get(d)?.forEach((animation) => animation.cancel());
  const duration = leaving ? 210 : 320;
  const options = { duration, fill: leaving ? "forwards" : "none" };
  const animations = [d.animate(keyframes, { ...options, easing: leaving ? LEAVE : ENTER })];
  if (d.matches(":modal")) {
    animations.push(d.animate([{ opacity: backdropFrom }, { opacity: leaving ? 0 : 1 }],
      { ...options, duration: leaving ? duration : 230, easing: "ease", pseudoElement: "::backdrop" }));
  }
  motions.set(d, animations);
  return animations;
}

function enter(d) {
  const opener = activator && !d.contains(activator) ? activator : null;
  if (opener) openers.set(d, opener);
  else openers.delete(d);
  if (!animated(d)) return;
  if (d.id === "ai-drawer") playAIDrawer(d);
  else play(d, frames(d), { backdropFrom: 0 });
}

function finish(d) {
  const exit = exits.get(d);
  if (!exit) return;
  exits.delete(d);
  delete d.dataset.closing;
  d.inert = exit.inert;
  nativeClose.call(d, exit.value);
  for (const a of exit.animations) a.cancel();
}

proto.close = function close(value) {
  if (exits.has(this)) return;
  if (!openDesc.get.call(this) || !animated(this)) return nativeClose.call(this, value);
  const animations = this.id === "ai-drawer" ? playAIDrawer(this, true) : play(this,
    [visual(this), frames(this)[0]], { leaving: true, backdropFrom: getComputedStyle(this, "::backdrop").opacity });
  const exit = { value, inert: this.inert, animations };
  exits.set(this, exit);
  this.dataset.closing = "";
  this.inert = true;
  const settle = () => { if (exits.get(this) === exit) finish(this); };
  exit.animations[0].finished.then(settle, settle);
};

for (const name of ["show", "showModal"]) {
  const native = proto[name];
  proto[name] = function (...args) {
    const exit = exits.get(this);
    if (exit) {
      exits.delete(this);
      delete this.dataset.closing;
      this.inert = exit.inert;
      if ((name === "showModal") === this.matches(":modal")) {
        const from = visual(this), backdropFrom = getComputedStyle(this, "::backdrop").opacity;
        if (animated(this)) {
          if (this.id === "ai-drawer") playAIDrawer(this);
          else play(this, [from, { opacity: 1, transform: "none", transformOrigin: from.transformOrigin }], { backdropFrom });
        }
        else exit.animations.forEach((animation) => animation.cancel());
        return;
      }
      nativeClose.call(this);
      for (const a of exit.animations) a.cancel();
    }
    native.apply(this, args);
    enter(this);
  };
}

Object.defineProperty(proto, "open", {
  configurable: true,
  enumerable: openDesc.enumerable,
  get() { return exits.has(this) ? false : openDesc.get.call(this); },
  set(value) {
    if (exits.has(this)) finish(this);
    openDesc.set.call(this, value);
  },
});

// Escape takes the same animated path unless a handler already claimed it.
window.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented || e.isComposing || !animated()) return;
  const top = [...document.querySelectorAll("dialog:modal")].filter((d) => !exits.has(d)).at(-1);
  if (!top) return;
  e.preventDefault();
  if (top.dispatchEvent(new Event("cancel", { cancelable: true }))) top.close();
});
// A page being hidden ends exits at once.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) for (const d of document.querySelectorAll("dialog[data-closing]")) finish(d);
});
reduced.addEventListener("change", () => {
  if (!reduced.matches) return;
  for (const d of document.querySelectorAll("dialog[open]")) {
    if (exits.has(d)) finish(d);
    else motions.get(d)?.forEach((animation) => animation.cancel());
  }
});

export const isClosing = (d) => exits.has(d);
