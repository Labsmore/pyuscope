// Motion panel: position readout, step / hold-to-jog buttons, keyboard, go to, click to center

import { api } from "./api.js";

// Press shorter than this: one step. Longer: jog until released
const HOLD_DELAY = 350;
// Z jogs slower than XY: fraction of the XY hold speed
const Z_JOG_SCALE = {fine: 0.1, coarse: 0.5};

const $ = (id) => document.getElementById(id);

function fmt(v, digits = 3) {
    return v === undefined || v === null ? "?" : Number(v).toFixed(digits);
}

function fmtMm(mm) {
    return Math.abs(mm) < 1 ? `${(mm * 1000).toFixed(0)} µm` : `${mm.toFixed(3)} mm`;
}

function isEditable(el) {
    return el && (el.tagName === "INPUT" || el.tagName === "SELECT" || el.tagName === "TEXTAREA"
        || el.isContentEditable);
}

// One press at a time (button or key): step on a short press, jog with keepalive on a long one
class Press {
    constructor(app) {
        this.app = app;
        this.current = null;
        app.on("jog", () => this.cancel());
        app.on("connection", (state) => {
            if (state !== "connected") {
                this.cancel();
            }
        });
        window.addEventListener("blur", () => this.cancel());
        document.addEventListener("visibilitychange", () => this.cancel());
    }

    // spec: {step(), axes() => jog axes, el: button to highlight}
    begin(spec) {
        this.cancel();
        const press = {spec, jogging: false, keepalive: null};
        press.timer = setTimeout(() => this.startJog(press), HOLD_DELAY);
        this.current = press;
        if (spec.el) {
            spec.el.classList.add("active");
        }
    }

    startJog(press) {
        if (press !== this.current) {
            return;
        }
        press.jogging = true;
        const period = this.app.state.jog.period * 1000;
        const send = () => {
            if (!this.app.events.send({type: "jog", axes: press.spec.axes()})) {
                this.app.error("Jog: not connected");
                this.cancel();
            }
        };
        send();
        press.keepalive = setInterval(send, period);
    }

    end(step) {
        const press = this.current;
        if (!press) {
            return;
        }
        this.current = null;
        clearTimeout(press.timer);
        clearInterval(press.keepalive);
        if (press.spec.el) {
            press.spec.el.classList.remove("active");
        }
        if (press.jogging) {
            this.app.events.send({type: "jog_stop"});
        } else if (step) {
            press.spec.step();
        }
    }

    release() {
        this.end(true);
    }

    cancel() {
        this.end(false);
    }
}

export function initMotion(app) {
    const readout = $("readout");
    const press = new Press(app);
    const gotoForm = $("goto");

    function objective() {
        return app.state.objective.config || {};
    }

    function viewMm() {
        const config = objective();
        const x = config.x_view || 1.0;
        return {x, y: config.y_view || x * 0.75};
    }

    function xyStepMm() {
        const frac = parseFloat($("xy-step").value);
        const view = viewMm();
        return {x: frac * view.x, y: frac * view.y};
    }

    function updateStepText() {
        const step = xyStepMm();
        $("xy-step-mm").textContent = `${fmtMm(step.x)} x ${fmtMm(step.y)}`;
    }

    function hasAxis(axis) {
        return app.state.limits.axes.includes(axis);
    }

    function move(pos, relative, what) {
        return app.run(what, () => api("POST", "motion/move", {...pos, relative}));
    }

    function stepFor(axis, dir, zmode) {
        if (axis === "z") {
            return dir * parseFloat($(zmode === "coarse" ? "z-coarse" : "z-fine").value);
        }
        return dir * xyStepMm()[axis];
    }

    function jogFor(axis, dir, zmode) {
        let speed = parseFloat($("jog-speed").value);
        if (axis === "z") {
            speed *= Z_JOG_SCALE[zmode || "fine"];
        }
        return {[axis]: dir * speed};
    }

    function pressSpec(axis, dir, zmode, el = null) {
        return {
            el,
            step: () => move({[axis]: stepFor(axis, dir, zmode)}, true, "Step"),
            axes: () => jogFor(axis, dir, zmode),
        };
    }

    // Buttons
    for (const button of document.querySelectorAll("button.dir")) {
        const axis = button.dataset.axis;
        const dir = parseInt(button.dataset.dir);
        const zmode = button.dataset.z;
        button.addEventListener("pointerdown", (ev) => {
            if (ev.button !== 0) {
                return;
            }
            ev.preventDefault();
            button.setPointerCapture(ev.pointerId);
            press.begin(pressSpec(axis, dir, zmode, button));
        });
        button.addEventListener("pointerup", () => press.release());
        button.addEventListener("pointercancel", () => press.cancel());
        button.addEventListener("lostpointercapture", () => press.cancel());
        // Long press on a phone would open a menu
        button.addEventListener("contextmenu", (ev) => ev.preventDefault());
    }

    // Keyboard
    const KEYS = {
        ArrowUp: ["y", 1],
        ArrowDown: ["y", -1],
        ArrowLeft: ["x", -1],
        ArrowRight: ["x", 1],
        PageUp: ["z", 1],
        PageDown: ["z", -1],
    };
    let pressedKey = null;
    document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
            press.cancel();
            app.stop();
            return;
        }
        const key = KEYS[ev.key];
        if (!key || isEditable(ev.target) || ev.ctrlKey || ev.altKey || ev.metaKey) {
            return;
        }
        ev.preventDefault();
        if (ev.repeat || !app.state || !hasAxis(key[0])) {
            return;
        }
        pressedKey = ev.key;
        press.begin(pressSpec(key[0], key[1], ev.shiftKey ? "coarse" : "fine"));
    });
    document.addEventListener("keyup", (ev) => {
        if (ev.key === pressedKey) {
            pressedKey = null;
            press.release();
        }
    });

    // Go to
    gotoForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const pos = {};
        for (const axis of ["x", "y", "z"]) {
            const input = gotoForm.elements[axis];
            if (!input.disabled && input.value.trim() !== "") {
                pos[axis] = parseFloat(input.value);
            }
        }
        if (!Object.keys(pos).length) {
            app.error("Go to: enter a position");
            return;
        }
        move(pos, false, "Go to");
    });

    function fillGoto() {
        for (const axis of ["x", "y", "z"]) {
            const input = gotoForm.elements[axis];
            const v = app.state.position[axis];
            input.value = v === undefined ? "" : fmt(v);
        }
    }
    $("goto-here").addEventListener("click", fillGoto);

    // Double click / tap on the video: center there
    const img = $("video");
    img.addEventListener("dblclick", (ev) => {
        ev.preventDefault();
        if (!app.state || !img.naturalWidth) {
            return;
        }
        // object-fit: contain => find the drawn image inside the element
        const r = img.getBoundingClientRect();
        const nw = img.naturalWidth;
        const nh = img.naturalHeight;
        const scale = Math.min(r.width / nw, r.height / nh);
        const dw = nw * scale;
        const dh = nh * scale;
        const fx = (ev.clientX - r.left - (r.width - dw) / 2) / dw;
        const fy = (ev.clientY - r.top - (r.height - dh) / 2) / dh;
        if (fx < 0 || fx > 1 || fy < 0 || fy > 1) {
            return;
        }
        // Same mm / pixel for both axes as the planner (x_view / image width)
        const xView = viewMm().x;
        let dx = (fx - 0.5) * xView;
        let dy = (0.5 - fy) * xView * nh / nw;
        const origin = app.state.limits.origin || "ll";
        if (origin[0] === "u") {
            dy = -dy;
        }
        if (origin[1] === "r") {
            dx = -dx;
        }
        move({x: dx, y: dy}, true, "Center");
    });

    // Display
    function updateReadout() {
        const pos = app.state.position;
        for (const span of readout.children) {
            span.textContent = fmt(pos[span.dataset.axis]);
        }
        $("readout-header").textContent = app.state.limits.axes
            .map((axis) => `${axis.toUpperCase()} ${fmt(pos[axis])}`).join(" ");
    }

    function updateMoving() {
        const motion = app.state.status.motion || {};
        readout.classList.toggle("moving", !!motion.active);
    }

    app.on("hello", () => {
        const limits = app.state.limits;
        readout.textContent = "";
        for (const axis of limits.axes) {
            const span = document.createElement("span");
            span.dataset.axis = axis;
            readout.appendChild(span);
        }
        for (const axis of ["x", "y", "z"]) {
            gotoForm.elements[axis].disabled = !limits.axes.includes(axis);
        }
        for (const button of document.querySelectorAll("button.dir")) {
            button.disabled = !limits.axes.includes(button.dataset.axis);
        }
        $("limits").textContent = "Soft limits: " + (Object.keys(limits.mins).map((axis) =>
            `${axis.toUpperCase()} ${fmt(limits.mins[axis], 1)} to ${fmt(limits.maxs[axis], 1)} mm`)
            .join(", ") || "none");
        updateReadout();
        updateMoving();
        updateStepText();
        if (gotoForm.elements.x.value === "") {
            fillGoto();
        }
    });
    app.on("position", updateReadout);
    app.on("status", updateMoving);
    app.on("objective", updateStepText);
    $("xy-step").addEventListener("change", updateStepText);
}
