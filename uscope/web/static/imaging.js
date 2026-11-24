// Imaging panel: objective selector + imager property controls generated from the schema
// Exposure, gain, auto exposure first, the rest under "More"

import { api } from "./api.js";

// Max rate of PATCHes while dragging a slider
const SEND_PERIOD = 150;
// Ranges wider than this get a log scale slider (ex: exposure in us)
const LOG_RATIO = 1000;
const SLIDER_STEPS = 1000;

const $ = (id) => document.getElementById(id);

function findGain(schema, taken) {
    const names = schema.map((p) => p.name).filter((n) => !taken.includes(n));
    return names.find((n) => /^(gain|analog_?gain|global_?gain)$/i.test(n))
        || names.find((n) => /gain/i.test(n)) || null;
}

// Int property: slider + number box
class IntControl {
    constructor(prop, onchange) {
        this.prop = prop;
        this.onchange = onchange;
        this.log = prop.min >= 0 && prop.max - prop.min > LOG_RATIO;
        this.range = document.createElement("input");
        this.range.type = "range";
        this.range.min = 0;
        this.range.max = this.log ? SLIDER_STEPS : prop.max - prop.min;
        this.number = document.createElement("input");
        this.number.type = "number";
        this.number.min = prop.min;
        this.number.max = prop.max;
        this.number.step = 1;
        this.elements = [this.range, this.number];
        this.range.addEventListener("input", () => {
            const v = this.fromSlider(parseFloat(this.range.value));
            this.number.value = v;
            this.onchange(v, false);
        });
        this.range.addEventListener("change", () => this.onchange(parseInt(this.number.value), true));
        this.number.addEventListener("change", () => {
            const v = Math.round(parseFloat(this.number.value));
            if (Number.isNaN(v)) {
                return;
            }
            const clamped = Math.max(prop.min, Math.min(prop.max, v));
            this.set(clamped);
            this.onchange(clamped, true);
        });
    }

    // log(v - min + 1) so a min of 0 works
    toSlider(v) {
        const p = this.prop;
        if (!this.log) {
            return v - p.min;
        }
        return Math.log(v - p.min + 1) / Math.log(p.max - p.min + 1) * SLIDER_STEPS;
    }

    fromSlider(s) {
        const p = this.prop;
        if (!this.log) {
            return Math.round(s + p.min);
        }
        return Math.round(Math.exp(s / SLIDER_STEPS * Math.log(p.max - p.min + 1)) - 1 + p.min);
    }

    set(v) {
        this.number.value = v;
        this.range.value = this.toSlider(v);
    }

    setDisabled(disabled) {
        this.range.disabled = disabled;
        this.number.disabled = disabled;
    }
}

class BoolControl {
    constructor(prop, onchange) {
        this.input = document.createElement("input");
        this.input.type = "checkbox";
        this.elements = [this.input];
        this.input.addEventListener("change", () => onchange(this.input.checked, true));
    }

    set(v) {
        this.input.checked = !!v;
    }

    setDisabled(disabled) {
        this.input.disabled = disabled;
    }
}

export function initImaging(app) {
    const objective = $("objective");
    // name => {control, row elements, editing, pending send state}
    let controls = {};

    objective.addEventListener("change", async () => {
        const name = objective.value;
        const ret = await app.run("Objective", () => api("POST", "objective", {name}));
        if (ret === undefined) {
            objective.value = app.state.objective.name;
        }
    });

    function updateObjective() {
        const obj = app.state.objective;
        objective.value = obj.name;
        const config = obj.config || {};
        const parts = [];
        if (config.x_view) {
            parts.push(`view ${config.x_view.toFixed(2)} mm`);
        }
        if (config.um_per_pixel) {
            parts.push(`${config.um_per_pixel.toPrecision(3)} µm/px`);
        }
        $("objective-info").textContent = parts.join(", ");
    }

    // Exposure follows auto exposure: don't fight it
    function updateDisabled() {
        const imager = app.state.imager;
        for (const [name, c] of Object.entries(controls)) {
            let disabled = c.prop.ro;
            if (name === imager.exposure && imager.auto_exposure
                    && imager.values[imager.auto_exposure]) {
                disabled = true;
            }
            c.control.setDisabled(disabled);
        }
    }

    function showValue(name) {
        const c = controls[name];
        const v = app.state.imager.values[name];
        if (c && !c.editing && v !== undefined && v !== null) {
            c.control.set(v);
        }
    }

    async function send(name, value) {
        const c = controls[name];
        c.inflight = true;
        const ret = await app.run(`Set ${name}`, () => api("PATCH", "imager/properties", {[name]: value}));
        c.inflight = false;
        if (ret === undefined) {
            c.queued = undefined;
            showValue(name);
            return;
        }
        Object.assign(app.state.imager.values, ret);
        if (c.queued !== undefined) {
            const next = c.queued;
            c.queued = undefined;
            schedule(name, next);
        } else if (!c.editing) {
            showValue(name);
        }
        updateDisabled();
    }

    // At most one request in flight per property, latest value wins
    function schedule(name, value) {
        const c = controls[name];
        if (c.inflight || Date.now() - c.tsent < SEND_PERIOD) {
            c.queued = value;
            clearTimeout(c.timer);
            if (!c.inflight) {
                c.timer = setTimeout(() => {
                    const v = c.queued;
                    c.queued = undefined;
                    if (v !== undefined) {
                        schedule(name, v);
                    }
                }, SEND_PERIOD);
            }
            return;
        }
        c.tsent = Date.now();
        send(name, value);
    }

    function addRow(container, prop) {
        const c = {prop, editing: false, inflight: false, queued: undefined, tsent: 0, timer: null};
        const onchange = (value) => schedule(prop.name, value);
        c.control = prop.type === "bool" ? new BoolControl(prop, onchange) : new IntControl(prop, onchange);
        const label = document.createElement("label");
        label.textContent = prop.name.replaceAll("_", " ");
        label.title = `${prop.name} (${prop.group})`;
        const id = `prop-${prop.name}`;
        c.control.elements[0].id = id;
        if (c.control.elements.length > 1) {
            c.control.elements[1].id = `${id}-value`;
        }
        label.htmlFor = id;
        container.appendChild(label);
        if (c.control.elements.length === 1) {
            c.control.elements[0].style.gridColumn = "2 / span 2";
        }
        for (const el of c.control.elements) {
            container.appendChild(el);
            // Server updates don't move a control under the user's finger
            el.addEventListener("pointerdown", () => { c.editing = true; });
            el.addEventListener("focus", () => { c.editing = true; });
            el.addEventListener("pointerup", () => { c.editing = document.activeElement === el; });
            el.addEventListener("blur", () => {
                c.editing = false;
                if (!c.inflight && c.queued === undefined) {
                    showValue(prop.name);
                }
            });
        }
        controls[prop.name] = c;
    }

    function build() {
        const imager = app.state.imager;
        const main = $("props-main");
        const more = $("props-more");
        main.textContent = "";
        more.textContent = "";
        controls = {};
        const schema = imager.schema;
        const first = [imager.exposure].filter((n) => n);
        const gain = findGain(schema, first.concat([imager.auto_exposure]));
        if (gain) {
            first.push(gain);
        }
        if (imager.auto_exposure) {
            first.push(imager.auto_exposure);
        }
        const byName = Object.fromEntries(schema.map((p) => [p.name, p]));
        for (const name of first) {
            if (byName[name]) {
                addRow(main, byName[name]);
            }
        }
        let group = null;
        for (const prop of schema) {
            if (first.includes(prop.name)) {
                continue;
            }
            if (prop.group !== group) {
                group = prop.group;
                const div = document.createElement("div");
                div.className = "group";
                div.textContent = group;
                more.appendChild(div);
            }
            addRow(more, prop);
        }
        $("props-more-box").hidden = !more.childElementCount;
        $("props-none").hidden = schema.length > 0;
        for (const name of Object.keys(controls)) {
            showValue(name);
        }
        updateDisabled();
    }

    app.on("hello", () => {
        const obj = app.state.objective;
        objective.textContent = "";
        for (const name of obj.names) {
            const option = document.createElement("option");
            option.value = name;
            option.textContent = name;
            objective.appendChild(option);
        }
        updateObjective();
        build();
    });
    app.on("objective", updateObjective);
    app.on("properties", (msg) => {
        for (const name of Object.keys(msg.values)) {
            showValue(name);
        }
        updateDisabled();
    });
    app.on("scan", () => {
        objective.disabled = app.state.scan.state !== "idle";
    });
}
