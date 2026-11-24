// Snapshot panel: capture, recent thumbnails, download

import { api, apiUrl } from "./api.js";

const RECENT = 24;

const $ = (id) => document.getElementById(id);

function fmtSize(n) {
    return n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.round(n / 1e3)} kB`;
}

export function initSnapshot(app) {
    const form = $("snapshot");
    const take = $("snapshot-take");
    const list = $("snapshots");
    let capturing = false;

    function render(snapshots) {
        list.textContent = "";
        for (const snap of snapshots) {
            const a = document.createElement("a");
            a.href = apiUrl(snap.url);
            a.download = snap.id;
            a.title = `Download ${snap.id} (${fmtSize(snap.size)})`;
            const img = document.createElement("img");
            img.loading = "lazy";
            img.alt = snap.id;
            img.src = apiUrl(snap.thumbnail_url);
            const name = document.createElement("span");
            name.textContent = snap.id;
            a.append(img, name);
            list.appendChild(a);
        }
    }

    async function refresh() {
        const ret = await app.run("Snapshots", () => api("GET", `snapshots?limit=${RECENT}`));
        if (ret) {
            render(ret.snapshots);
        }
    }

    function updateTake() {
        const scanning = app.state.scan && app.state.scan.state !== "idle";
        take.disabled = capturing || !!scanning;
        take.textContent = capturing ? "Capturing…" : "Capture";
    }

    form.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        if (capturing) {
            return;
        }
        capturing = true;
        updateTake();
        const body = {
            name: $("snapshot-name").value.trim() || "snapshot",
            format: $("snapshot-format").value,
            scalebar: $("snapshot-scalebar").checked,
        };
        const snap = await app.run("Snapshot", () => api("POST", "snapshots", body));
        capturing = false;
        updateTake();
        if (snap) {
            await refresh();
        }
    });

    app.on("hello", () => {
        const formats = $("snapshot-format");
        const cur = formats.value;
        formats.textContent = "";
        for (const fmt of app.state.snapshot.formats) {
            const option = document.createElement("option");
            option.value = fmt;
            option.textContent = fmt;
            formats.appendChild(option);
        }
        formats.value = cur || app.state.snapshot.default_format;
        updateTake();
        refresh();
    });
    app.on("scan", updateTake);
}
