// Panorama panel: XY3P corners, scan start / progress / pause / stop, results with quick pano and zip

import { api, apiUrl } from "./api.js";

const CORNERS = [
    ["ll", "Lower left"],
    ["ul", "Upper left"],
    ["lr", "Lower right"],
];
const RECENT = 20;
// Stage counts as at a corner within this (mm)
const AT_CORNER = 0.002;

const $ = (id) => document.getElementById(id);

function fmt(v) {
    return v === undefined || v === null ? "?" : Number(v).toFixed(3);
}

function fmtSize(n) {
    if (n > 1e9) {
        return `${(n / 1e9).toFixed(2)} GB`;
    }
    return n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} kB`;
}

function fmtDuration(s) {
    s = Math.max(0, Math.round(s));
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const sec = `${s % 60}`.padStart(2, "0");
    return h ? `${h}:${`${m}`.padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

function fmtTime(t) {
    return new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
}

function fmtDate(t) {
    return new Date(t * 1000).toLocaleString([], {
        month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    });
}

function atCorner(pos, corner) {
    return Object.entries(corner).every(([axis, v]) => pos[axis] !== undefined
        && Math.abs(pos[axis] - v) <= AT_CORNER);
}

export function initScan(app) {
    const form = $("scan-form");
    const start = $("scan-start");
    const pause = $("scan-pause");
    const stop = $("scan-stop");
    const list = $("scans");
    const rows = {};
    let starting = false;
    let planSeq = 0;
    // Local ETA countdown between progress updates
    let eta = null;
    let etaTimer = null;
    // Refresh the results when one of these changes
    let resultsKey = null;

    const scanState = () => (app.state.scan ? app.state.scan.state : "idle");
    const scanning = () => scanState() !== "idle";

    for (const [name, label] of CORNERS) {
        const row = document.createElement("div");
        row.className = "corner";
        row.dataset.corner = name;
        const title = document.createElement("span");
        title.className = "corner-name";
        title.textContent = label;
        const pos = document.createElement("span");
        pos.className = "corner-pos";
        const set = document.createElement("button");
        set.type = "button";
        set.textContent = "Set";
        set.title = `Set the ${label.toLowerCase()} corner to the current position`;
        set.addEventListener("click", () => app.run(`Set ${label.toLowerCase()} corner`, async () => {
            applyXY3P(await api("PUT", `scan/xy3p/corners/${name}`));
        }));
        const go = document.createElement("button");
        go.type = "button";
        go.textContent = "Go";
        go.title = `Move to the ${label.toLowerCase()} corner`;
        go.addEventListener("click", () => app.run(`Go to ${label.toLowerCase()} corner`,
            () => api("POST", `scan/xy3p/corners/${name}/goto`)));
        const clear = document.createElement("button");
        clear.type = "button";
        clear.textContent = "✕";
        clear.title = `Clear the ${label.toLowerCase()} corner`;
        clear.addEventListener("click", () => app.run(`Clear ${label.toLowerCase()} corner`, async () => {
            applyXY3P(await api("DELETE", `scan/xy3p/corners/${name}`));
        }));
        row.append(title, pos, set, go, clear);
        $("corners").appendChild(row);
        rows[name] = {row, pos, set, go, clear};
    }

    $("corners-clear").addEventListener("click", () => app.run("Clear corners", async () => {
        applyXY3P(await api("DELETE", "scan/xy3p/corners"));
    }));

    // Full GET /scan/xy3p body (corners + plan)
    function applyXY3P(xy3p) {
        planSeq++;
        app.state.xy3p = xy3p;
        renderCorners();
        renderPlan();
    }

    // The xy3p event only carries corners: fetch the plan, ignoring stale answers
    async function refreshPlan() {
        const seq = ++planSeq;
        const xy3p = await app.run("Scan plan", () => api("GET", "scan/xy3p"));
        if (xy3p && seq === planSeq) {
            app.state.xy3p = xy3p;
            renderCorners();
            renderPlan();
        }
    }

    function renderCorners() {
        const corners = app.state.xy3p.corners || {};
        const pos = app.state.position || {};
        const busy = scanning();
        for (const [name] of CORNERS) {
            const r = rows[name];
            const corner = corners[name];
            r.row.classList.toggle("set", !!corner);
            r.row.classList.toggle("here", !!corner && atCorner(pos, corner));
            r.pos.textContent = corner
                ? ["x", "y", "z"].filter((a) => a in corner).map((a) => fmt(corner[a])).join(", ")
                : "not set";
            r.set.disabled = busy;
            r.go.disabled = busy || !corner;
            r.clear.disabled = busy || !corner;
        }
        $("corners-clear").disabled = busy || Object.keys(corners).length === 0;
    }

    function renderPlan() {
        const xy3p = app.state.xy3p;
        const el = $("scan-plan");
        el.classList.remove("error");
        if (xy3p.plan) {
            const p = xy3p.plan;
            el.textContent = `${p.cols} x ${p.rows} = ${p.images} images, `
                + `${p.width.toFixed(2)} x ${p.height.toFixed(2)} mm`;
        } else if (xy3p.complete && xy3p.plan_error) {
            el.textContent = xy3p.plan_error;
            el.classList.add("error");
        } else {
            const missing = CORNERS.filter(([name]) => !(xy3p.corners || {})[name]).length;
            el.textContent = missing ? `Set ${missing} more corner${missing > 1 ? "s" : ""}` : "";
        }
        updateControls();
    }

    function updateControls() {
        const state = scanState();
        const busy = state !== "idle";
        start.disabled = starting || busy || !app.state.xy3p.plan;
        start.textContent = starting ? "Starting…" : "Start scan";
        pause.disabled = !(state === "running" || state === "paused");
        pause.textContent = state === "paused" ? "Resume" : "Pause";
        stop.disabled = !busy;
        for (const el of form.querySelectorAll("input")) {
            el.disabled = busy;
        }
    }

    function renderEta() {
        const el = $("scan-eta");
        if (eta === null) {
            el.textContent = "";
            return;
        }
        const left = eta.remaining - (performance.now() - eta.at) / 1000;
        el.textContent = `ETA ${fmtDuration(left)} (${fmtTime(Date.now() / 1000 + Math.max(0, left))})`;
    }

    function renderProgress() {
        const scan = app.state.scan || {state: "idle"};
        const box = $("scan-progress");
        const busy = scan.state !== "idle";
        box.hidden = !busy;
        if (busy) {
            const p = scan.progress || {};
            const total = p.images_to_capture || 0;
            const done = p.images_captured || 0;
            const bar = $("scan-bar");
            if (total) {
                bar.max = total;
                bar.value = done;
            } else {
                bar.removeAttribute("value");
            }
            const name = scan.current && (scan.current.id || scan.current.name);
            let text = scan.state;
            if (scan.state === "autofocusing") {
                text = "autofocusing corners";
            } else if (total) {
                text = `${scan.state}: ${done} / ${total} images`;
            }
            $("scan-progress-text").textContent = name ? `${text} · ${name}` : text;
            if (scan.state === "running" && p.remaining_time !== undefined && p.remaining_time !== null) {
                if (!eta || eta.remaining !== p.remaining_time) {
                    eta = {remaining: p.remaining_time, at: performance.now()};
                }
            } else {
                eta = null;
            }
        } else {
            eta = null;
        }
        renderEta();
        clearInterval(etaTimer);
        etaTimer = eta ? setInterval(renderEta, 1000) : null;

        const last = $("scan-last");
        if (scan.last && !busy) {
            const l = scan.last;
            last.textContent = `Last scan ${l.id || l.name || ""}: ${l.result} at ${fmtTime(l.t)}`
                + (scan.postprocessing ? " · making quick pano…" : "");
            last.dataset.result = l.result;
        } else {
            last.textContent = scan.postprocessing ? "Making quick pano…" : "";
            delete last.dataset.result;
        }
    }

    function renderResults(scans) {
        list.textContent = "";
        if (!scans.length) {
            const none = document.createElement("div");
            none.className = "small hint";
            none.textContent = "No scans yet";
            list.appendChild(none);
            return;
        }
        const currentId = app.state.scan && app.state.scan.current ? app.state.scan.current.id : null;
        for (const s of scans) {
            const item = document.createElement("div");
            item.className = "scan-item";
            item.dataset.id = s.id;
            const preview = document.createElement("div");
            preview.className = "scan-preview";
            if (s.quick_pano_url) {
                const url = `${apiUrl(s.quick_pano_url)}?t=${s.mtime}`;
                const a = document.createElement("a");
                a.href = url;
                a.target = "_blank";
                a.title = "Open the quick pano";
                const img = document.createElement("img");
                img.loading = "lazy";
                img.alt = `${s.id} quick pano`;
                img.src = url;
                a.appendChild(img);
                preview.appendChild(a);
            } else {
                const make = document.createElement("button");
                make.type = "button";
                make.className = "make-pano";
                make.textContent = "Quick pano";
                make.title = "Stitch a quick preview (images placed by stage position, no blending)";
                make.disabled = s.id === currentId || s.images === 0;
                make.addEventListener("click", async () => {
                    make.disabled = true;
                    make.textContent = "Stitching…";
                    const ret = await app.run(`Quick pano ${s.id}`,
                        () => api("POST", `scans/${encodeURIComponent(s.id)}/quick_pano`));
                    if (ret) {
                        refreshResults();
                    } else {
                        make.disabled = false;
                        make.textContent = "Quick pano";
                    }
                });
                preview.appendChild(make);
            }
            const info = document.createElement("div");
            info.className = "scan-info";
            const name = document.createElement("div");
            name.className = "scan-id";
            name.textContent = s.id;
            const meta = document.createElement("div");
            meta.className = "small hint";
            meta.textContent = `${s.images} images · ${fmtSize(s.size)} · ${fmtDate(s.mtime)}`;
            const zip = document.createElement("a");
            zip.className = "scan-zip";
            zip.href = apiUrl(s.zip_url);
            zip.download = `${s.id}.zip`;
            zip.textContent = "Download zip";
            if (s.id === currentId) {
                zip.hidden = true;
                meta.textContent += " · scanning";
            }
            info.append(name, meta, zip);
            item.append(preview, info);
            list.appendChild(item);
        }
    }

    async function refreshResults() {
        const ret = await app.run("Scans", () => api("GET", `scans?limit=${RECENT}`));
        if (ret) {
            renderResults(ret.scans);
        }
    }

    function scanChanged(force = false) {
        const scan = app.state.scan || {};
        const key = JSON.stringify([scan.current && scan.current.id, scan.last && scan.last.t,
            scan.postprocessing]);
        if (force || key !== resultsKey) {
            resultsKey = key;
            refreshResults();
        }
    }

    form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (starting || scanning()) {
            return;
        }
        starting = true;
        updateControls();
        const body = {
            name: $("scan-name").value.trim() || "scan",
            autofocus: $("scan-autofocus").checked,
            quick_pano: $("scan-quick-pano").checked,
        };
        const ret = await app.run("Start scan", () => api("POST", "scan", body));
        starting = false;
        if (ret) {
            app.state.scan = ret;
            renderProgress();
            renderCorners();
        }
        updateControls();
    });

    pause.addEventListener("click", () => {
        const resume = scanState() === "paused";
        app.run(resume ? "Resume scan" : "Pause scan", async () => {
            app.state.scan = await api("POST", resume ? "scan/resume" : "scan/pause");
            renderProgress();
            updateControls();
        });
    });

    stop.addEventListener("click", () => app.run("Stop scan", () => api("POST", "scan/stop")));

    app.on("hello", () => {
        renderCorners();
        renderPlan();
        renderProgress();
        scanChanged(true);
    });
    app.on("xy3p", () => {
        renderCorners();
        refreshPlan();
    });
    app.on("objective", refreshPlan);
    app.on("position", renderCorners);
    app.on("scan", () => {
        renderCorners();
        renderProgress();
        updateControls();
        scanChanged();
    });
}
