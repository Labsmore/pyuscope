// Browser UI entry point: shared state + event dispatch, the panels live in their own modules
//
// app.state is GET /api/v1/state, kept current from /api/v1/events messages
// app.on(type, fn): fn(msg) after app.state was updated. "hello" = full state (re)loaded

import { api, ApiError, EventSocket } from "./api.js";
import { VideoStream } from "./video.js";
import { initMotion } from "./motion.js";
import { initImaging } from "./imaging.js";
import { initSnapshot } from "./snapshot.js";
import { initScan } from "./scan.js";

const LOG_MAX = 500;

const $ = (id) => document.getElementById(id);

class App {
    constructor() {
        this.state = null;
        this.handlers = {};
        this.events = new EventSocket();
        this.events.onmessage = (msg) => this.message(msg);
        this.events.onstate = (state) => this.connState(state);
        this.toastTimer = null;
    }

    on(type, fn) {
        (this.handlers[type] = this.handlers[type] || []).push(fn);
    }

    emit(type, msg) {
        for (const fn of this.handlers[type] || []) {
            try {
                fn(msg);
            } catch (e) {
                console.error(e);
                this.log(`UI error: ${e.message}`, true);
            }
        }
    }

    message(msg) {
        const state = this.state;
        switch (msg.type) {
        case "hello":
            this.state = msg.state;
            $("log").textContent = "";
            msg.log.forEach((line) => this.log(line.msg));
            break;
        case "position":
            state.position = msg.pos;
            break;
        case "status":
            state.status = msg.status;
            break;
        case "properties":
            Object.assign(state.imager.values, msg.values);
            break;
        case "objective":
            state.objective.name = msg.name;
            state.objective.config = msg.config;
            break;
        case "xy3p":
            state.xy3p.corners = msg.corners;
            break;
        case "scan":
            state.scan = msg.scan;
            break;
        case "log":
            this.log(msg.msg);
            break;
        case "jog":
            if (msg.reason) {
                this.log(`Jog stopped: ${msg.reason}`);
            }
            break;
        case "error":
            this.error(msg.detail);
            break;
        }
        if (this.state) {
            this.emit(msg.type, msg);
        }
    }

    connState(state) {
        const el = $("conn");
        el.dataset.state = state;
        el.textContent = state;
        this.emit("connection", state);
    }

    log(text, error = false) {
        const log = $("log");
        const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 20;
        const line = document.createElement("div");
        line.textContent = text;
        if (error) {
            line.className = "error";
        }
        log.appendChild(line);
        while (log.childElementCount > LOG_MAX) {
            log.firstElementChild.remove();
        }
        if (atBottom) {
            log.scrollTop = log.scrollHeight;
        }
    }

    toast(text) {
        const el = $("toast");
        el.textContent = text;
        el.hidden = false;
        clearTimeout(this.toastTimer);
        this.toastTimer = setTimeout(() => { el.hidden = true; }, 4000);
    }

    error(text) {
        this.log(text, true);
        this.toast(text);
    }

    // Run an async API call, report failures. Returns its result or undefined
    async run(what, fn) {
        try {
            return await fn();
        } catch (e) {
            const detail = e instanceof ApiError ? e.message : `${e}`;
            this.error(`${what}: ${detail}`);
            return undefined;
        }
    }

    stop() {
        this.log("Stop");
        // Websocket first: no HTTP round trip queued behind other requests
        if (!this.events.send({type: "stop"})) {
            this.run("Stop", () => api("POST", "motion/stop"));
        }
    }

    busyText() {
        const status = this.state.status;
        if (this.state.scan && this.state.scan.state !== "idle") {
            return `scan ${this.state.scan.state}`;
        }
        if (status.taking_snapshot) {
            return "snapshot";
        }
        if (status.autofocusing) {
            return "autofocus";
        }
        if (status.motion && status.motion.active) {
            return "moving";
        }
        return status.busy ? "busy" : "idle";
    }

    updateBusy() {
        const el = $("busy");
        const text = this.busyText();
        el.textContent = text;
        el.dataset.state = text === "idle" ? "idle" : "busy";
    }
}

function initHeader(app) {
    $("stop").addEventListener("click", () => app.stop());
    app.on("hello", () => {
        const state = app.state;
        $("model").textContent = state.microscope.model || "";
        $("version").textContent = state.version.description || "";
        document.title = `pyuscope ${state.microscope.model || ""}`;
        app.updateBusy();
    });
    app.on("status", () => app.updateBusy());
    app.on("scan", () => app.updateBusy());
}

function videoOptions(app, img) {
    const caps = app.state.video.caps;
    const phone = window.matchMedia("(pointer: coarse)").matches;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const clamp = (v, [lo, hi]) => Math.max(lo, Math.min(hi, Math.round(v)));
    return {
        width: clamp(img.clientWidth * dpr, caps.width),
        height: clamp(img.clientHeight * dpr, caps.height),
        fps: phone ? 5 : 10,
        quality: phone ? 60 : 70,
    };
}

function initVideo(app) {
    const img = $("video");
    const overlay = $("video-overlay");
    let video = null;
    app.on("hello", () => {
        if (video) {
            return;
        }
        video = new VideoStream(img, videoOptions(app, img));
        app.video = video;
        video.onstate = (state) => {
            $("video-state").textContent = `video ${state}`;
            overlay.hidden = state === "live" || video.frames > 0;
            if (!overlay.hidden) {
                overlay.textContent = `video ${state}`;
            }
        };
        video.oninfo = (info) => {
            $("video-info").textContent =
                `${info.width}x${info.height} of ${info.source_width}x${info.source_height}`;
        };
        video.start();
        // Ask for a bigger / smaller stream when the element size changes a lot
        let resizeTimer = null;
        new ResizeObserver(() => {
            clearTimeout(resizeTimer);
            resizeTimer = setTimeout(() => {
                const want = videoOptions(app, img);
                const have = video.options;
                if (Math.abs(want.width - have.width) > 0.2 * have.width
                        || Math.abs(want.height - have.height) > 0.2 * have.height) {
                    video.configure({width: want.width, height: want.height});
                }
            }, 500);
        }).observe(img);
    });
}

const app = new App();
window.pyuscope = app;
initHeader(app);
initVideo(app);
initMotion(app);
initImaging(app);
initSnapshot(app);
initScan(app);
app.events.connect();
