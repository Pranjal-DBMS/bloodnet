(() => {
    const {url, login, token, user, seconds} = document.currentScript.dataset;
    const page = document.documentElement;
    let deadline = Date.now() + Number(seconds) * 1000;
    let timer, pending, heartbeat;
    let lastSent = 0;

    function schedule() {
        clearTimeout(timer);
        timer = setTimeout(() => check(false), Math.max(100, deadline - Date.now() + 100));
    }

    function check(active) {
        if (Date.now() >= deadline) page.style.visibility = "hidden";
        if (pending) return;
        const sent = Date.now();
        pending = fetch(url, {
            method: active ? "POST" : "GET",
            headers: {"X-CSRFToken": token},
            cache: "no-store",
            keepalive: active,
            signal: AbortSignal.timeout(10000)
        }).then(async response => {
            if (response.status === 401 || response.status === 403) {
                location.replace(login);
                return;
            }
            if (!response.ok || response.redirected) throw Error();
            const state = await response.json();
            if (state.user !== user) return location.replace(login);
            deadline = sent + state.seconds * 1000;
            if (!document.hidden) page.style.visibility = "";
            schedule();
        }).catch(() => {
            if (sent >= deadline) location.replace(login);
            else if (page.style.visibility === "hidden") location.reload();
            else schedule();
        }).finally(() => { pending = null; });
    }

    function activity(event) {
        if (!event.isTrusted || document.hidden || heartbeat) return;
        heartbeat = setTimeout(() => {
            heartbeat = null;
            lastSent = Date.now();
            check(lastSent < deadline);
        }, Math.max(0, lastSent + 30000 - Date.now()));
    }

    for (const event of ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"]) {
        window.addEventListener(event, activity, {passive: true});
    }
    function hide() {
        page.style.visibility = "hidden";
        if (heartbeat && Date.now() < deadline) check(true);
        clearTimeout(heartbeat);
        heartbeat = null;
    }
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) hide();
        else check(false);
    });
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", event => {
        if (event.persisted) check(false);
    });
    schedule();
})();
