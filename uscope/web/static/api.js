// REST helpers and the /api/v1/events websocket (see uscope/web/api.py)

import { wsUrl } from "./video.js";

const PING_PERIOD = 5000;
const DEAD_TIMEOUT = 15000;
const RETRY_MIN = 500;
const RETRY_MAX = 5000;

export class ApiError extends Error {
    constructor(status, detail) {
        super(detail);
        this.status = status;
    }
}

function errorDetail(body, response) {
    if (body && typeof body.detail === "string") {
        return body.detail;
    }
    if (body && Array.isArray(body.detail)) {
        // pydantic validation errors
        return body.detail.map((e) => `${(e.loc || []).join(".")}: ${e.msg}`).join(", ");
    }
    return `${response.status} ${response.statusText}`;
}

// api("POST", "motion/move", {x: 1}) => parsed JSON. Throws ApiError
export async function api(method, path, body = undefined) {
    const init = {method, headers: {}};
    if (body !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(body);
    }
    // Relative: works behind a reverse proxy under a sub path
    const response = await fetch(new URL("api/v1/" + path, document.baseURI), init);
    let ret = null;
    const text = await response.text();
    if (text) {
        try {
            ret = JSON.parse(text);
        } catch (e) {
            ret = null;
        }
    }
    if (!response.ok) {
        throw new ApiError(response.status, errorDetail(ret, response));
    }
    return ret;
}

export function apiUrl(path) {
    return new URL(path, document.baseURI).href;
}

// Event websocket with auto reconnect
// onmessage(msg), onstate("connecting" | "connected" | "disconnected")
export class EventSocket {
    constructor() {
        this.onmessage = null;
        this.onstate = null;
        this.ws = null;
        this.state = null;
        this.retryDelay = RETRY_MIN;
        this.retryTimer = null;
        this.lastRx = 0;
        setInterval(() => this.ping(), PING_PERIOD);
    }

    setState(state) {
        if (state === this.state) {
            return;
        }
        this.state = state;
        if (this.onstate) {
            this.onstate(state);
        }
    }

    connect() {
        clearTimeout(this.retryTimer);
        this.retryTimer = null;
        this.setState("connecting");
        const ws = new WebSocket(wsUrl("api/v1/events"));
        this.ws = ws;
        this.lastRx = Date.now();
        ws.onmessage = (ev) => {
            if (ws !== this.ws) {
                return;
            }
            this.lastRx = Date.now();
            const msg = JSON.parse(ev.data);
            if (msg.type === "hello") {
                this.retryDelay = RETRY_MIN;
                this.setState("connected");
            }
            if (this.onmessage) {
                this.onmessage(msg);
            }
        };
        ws.onclose = () => {
            if (ws !== this.ws) {
                return;
            }
            this.ws = null;
            this.setState("disconnected");
            this.scheduleReconnect();
        };
    }

    scheduleReconnect() {
        if (this.retryTimer) {
            return;
        }
        this.retryTimer = setTimeout(() => this.connect(), this.retryDelay);
        this.retryDelay = Math.min(RETRY_MAX, this.retryDelay * 2);
    }

    isOpen() {
        return this.ws && this.ws.readyState === WebSocket.OPEN;
    }

    // Returns false if not connected
    send(msg) {
        if (!this.isOpen()) {
            return false;
        }
        this.ws.send(JSON.stringify(msg));
        return true;
    }

    ping() {
        if (!this.ws) {
            return;
        }
        if (Date.now() - this.lastRx > DEAD_TIMEOUT) {
            const ws = this.ws;
            this.ws = null;
            ws.close();
            this.setState("disconnected");
            this.scheduleReconnect();
            return;
        }
        this.send({type: "ping"});
    }
}
