(() => {
    "use strict";

    const byId = id => document.getElementById(id);
    const gpsOptions = { enableHighAccuracy: true, timeout: 15000, maximumAge: 10000 };
    const directions = (lat, lon) =>
        "https://www.google.com/maps/dir/?api=1&destination=" + encodeURIComponent(lat + "," + lon);

    function setupAddress(form) {
        const field = name => form.elements.namedItem(name);
        const fields = ["address", "city", "state", "pincode"].map(field).filter(Boolean);
        const panel = document.createElement("section");
        panel.className = "geo-panel";
        panel.innerHTML = `
            <h3>Check the destination</h3>
            <p>Enter an Indian address, city or PIN above, then search. A PIN identifies an area.
               Check the suggested point before saving.</p>
            <div class="geo-actions">
                <button type="button" id="lookup-address">Find address</button>
                <button type="button" id="lookup-area">Find PIN or city only</button>
                <button type="button" id="measure-distance">Show my distance</button>
                <a id="destination-map" target="_blank" rel="noreferrer" hidden>Directions ↗</a>
            </div>
            <small>Find address sends the entered location to OpenStreetMap. Do not enter private details.
                Measuring distance keeps your current position on this device.</small>
            <p role="status" id="address-feedback"></p>
            <div id="address-options"></div>
            <strong id="destination-distance" aria-live="polite"></strong>`;
        const anchor = field("longitude").closest("p, .registration-field") || field("longitude");
        (anchor.closest(".registration-fields") || anchor).after(panel);
        const feedback = byId("address-feedback");
        const options = byId("address-options");
        const measure = byId("measure-distance");
        const map = byId("destination-map");
        let origin;
        let watcher = null;
        let revision = 0;

        function preview() {
            const a = field("latitude").value;
            const b = field("longitude").value;
            const valid = !!a && !!b && Math.abs(+a) <= 90 && Math.abs(+b) <= 180;
            map.hidden = !valid;
            if (valid) map.href = directions(a, b);
            byId("destination-distance").textContent = origin && valid
                ? calculateDistance(origin.latitude, origin.longitude, +a, +b).toFixed(2) +
                  " km straight-line distance · GPS ±" + Math.round(origin.accuracy) + " m"
                : "";
        }

        function stop() {
            if (watcher !== null) navigator.geolocation.clearWatch(watcher);
            watcher = null;
            origin = null;
            measure.textContent = "Show my distance";
            preview();
        }

        measure.onclick = () => {
            if (watcher !== null) return stop();
            if (!navigator.geolocation) {
                feedback.textContent = "GPS unavailable. Use a secure connection or localhost.";
                return;
            }
            measure.textContent = "Stop live distance";
            feedback.textContent = "Allow location access and select a destination.";
            watcher = navigator.geolocation.watchPosition(({coords}) => {
                origin = coords;
                preview();
            }, () => {
                stop();
                feedback.textContent = "Could not get your position. Check location permissions.";
            }, gpsOptions);
        };
        window.addEventListener("pagehide", stop);
        for (const item of fields) {
            item.addEventListener("input", () => {
                revision++;
                options.replaceChildren();
                if (field("latitude").value || field("longitude").value) {
                    field("latitude").value = field("longitude").value = "";
                    feedback.textContent = "Address changed. Choose a new point before saving.";
                }
                preview();
            });
        }
        for (const name of ["latitude", "longitude"]) {
            field(name).addEventListener("input", preview);
        }
        form.addEventListener("change", preview);
        byId("locate").addEventListener("click", () => {
            revision++;
            options.replaceChildren();
        });
        byId("lookup-address").onclick = () => lookup(false);
        byId("lookup-area").onclick = () => lookup(true);
        async function lookup(areaOnly) {
            const address = areaOnly
                ? field("pincode").value.trim() || field("city").value.trim()
                : fields.map(f => f.value.trim()).filter(Boolean).join(", ");
            if (!address) {
                feedback.textContent = "Enter an address, city or PIN first.";
                return;
            }
            const request = ++revision;
            options.replaceChildren();
            feedback.textContent = "Looking up this address…";
            try {
                const response = await fetch("/api/address-search/", {
                    method: "POST",
                    body: new URLSearchParams({address, csrfmiddlewaretoken: field("csrfmiddlewaretoken").value})
                });
                const data = await response.json();
                if (request !== revision) return;
                if (!response.ok) {
                    feedback.textContent = data.message;
                    return;
                }
                feedback.textContent = data.matches.length
                    ? "Select a suggested point. Use GPS at the site for better precision."
                    : "No match. Try the city or PIN alone, or enter the coordinates manually.";
                for (const place of data.matches) {
                    const button = document.createElement("button");
                    button.type = "button";
                    button.textContent = place.label;
                    button.onclick = () => {
                        for (const name of ["city", "state", "pincode"]) {
                            if (!field(name).value && place[name]) field(name).value = place[name];
                        }
                        field("latitude").value = place.latitude;
                        field("longitude").value = place.longitude;
                        feedback.textContent = "Approximate point: " + place.label;
                        options.replaceChildren();
                        preview();
                    };
                    options.append(button);
                }
            } catch {
                if (request === revision) feedback.textContent = "Address search failed. Try GPS or manual coordinates.";
            }
        }
        preview();
    }

    function setupNearby(form) {
        const status = byId("nearby-location-status");
        const results = byId("live-results");
        const lat = form.elements.latitude;
        const lon = form.elements.longitude;
        const start = byId("detect-nearby-location");
        const maps = byId("maps-search");
        const initialMaps = maps.href;
        const external = byId("public-results");
        let watcher = null;
        let timer, pending, refresh, externalRequest;
        let page = new URLSearchParams(location.search).get("page") || 1;

        function search(delay = 0) {
            clearTimeout(timer);
            pending?.abort();
            timer = setTimeout(async () => {
                if (!form.checkValidity()) return;
                const controller = new AbortController();
                pending = controller;
                const params = new URLSearchParams(new FormData(form));
                params.set("page", page);
                try {
                    const response = await fetch(form.action, {
                        method: "POST", body: params,
                        headers: {"X-CSRFToken": byId("search-token").firstElementChild.value},
                        signal: controller.signal, cache: "no-store"
                    });
                    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
                    const content = doc.getElementById("live-results");
                    if (!response.ok || !content) throw Error();
                    if (controller.signal.aborted) return;
                    results.replaceChildren(...content.childNodes);
                    const error = doc.querySelector("#nearby-search-form .errorlist");
                    if (error) results.textContent = error.textContent;
                    else if (watcher !== null) {
                        status.textContent = "Live location on · Updated " + new Date().toLocaleTimeString() +
                            " · Stock refreshes every 30 seconds.";
                    }
                } catch (error) {
                    if (!controller.signal.aborted) status.textContent = "Results could not refresh. Check your connection or sign in again.";
                }
            }, delay);
        }

        function changeFilters() {
            page = 1;
            search(350);
        }
        form.addEventListener("input", changeFilters);
        form.addEventListener("submit", event => {
            event.preventDefault();
            page = 1;
            if (form.elements.radius.value && !lat.value) return start.click();
            search();
        });
        results.addEventListener("click", event => {
            const link = event.target.closest(".records-pagination a");
            if (!link) return;
            event.preventDefault();
            page = new URL(link.href).searchParams.get("page");
            search();
        });
        function stop() {
            if (watcher !== null) navigator.geolocation.clearWatch(watcher);
            watcher = null;
            clearInterval(refresh);
            refresh = null;
            clearTimeout(timer);
            pending?.abort();
            externalRequest?.abort();
            external.replaceChildren();
            maps.href = initialMaps;
            lat.value = lon.value = "";
            start.disabled = false;
            start.textContent = "Use my location";
        }
        window.addEventListener("pagehide", stop);
        byId("clear-nearby-location").onclick = () => {
            stop();
            form.elements.radius.value = "";
            status.textContent = "Location off. Search by city, bank or PIN.";
            changeFilters();
        };
        start.onclick = () => {
            if (!navigator.geolocation) {
                status.textContent = "Location unavailable. Search by city or PIN.";
                return;
            }
            start.disabled = true;
            status.textContent = "Waiting for your location…";
            watcher = navigator.geolocation.watchPosition(({coords}) => {
                const a = coords.latitude.toFixed(4);
                const b = coords.longitude.toFixed(4);
                if (a === lat.value && b === lon.value && refresh) return;
                if (external.childElementCount && calculateDistance(+lat.value, +lon.value, +a, +b) > 0.1) {
                    external.textContent = "Location changed. Search the public map again for updated distances.";
                }
                lat.value = a;
                lon.value = b;
                start.textContent = "Live location on";
                maps.href = "https://www.google.com/maps/search/?api=1&query=" +
                    encodeURIComponent("blood banks near " + a + "," + b);
                if (!refresh) refresh = setInterval(() => {
                    if (!document.hidden) search();
                }, 30000);
                page = 1;
                search();
            }, () => {
                stop();
                form.elements.radius.value = "";
                status.textContent = "Location unavailable. Check permission or search by city or PIN.";
                changeFilters();
            }, gpsOptions);
        };
        byId("public-banks").onclick = async () => {
            if (!lat.value || !lon.value) {
                external.textContent = "Select Use my location above first.";
                return;
            }
            externalRequest?.abort();
            const controller = new AbortController();
            externalRequest = controller;
            const a = Number(lat.value).toFixed(3);
            const b = Number(lon.value).toFixed(3);
            external.textContent = "Searching public listings…";
            const area = "(around:10000," + a + "," + b + ")";
            const query = '[out:json][timeout:12];(nwr' + area +
                '["healthcare"~"^(blood_bank|blood_donation)$"];nwr' + area +
                '["name"~"blood ?bank|blood cent(re|er)",i];);out center;';
            const timeout = setTimeout(() => controller.abort(), 18000);
            try {
                const response = await fetch("https://overpass-api.de/api/interpreter", {
                    method:"POST", body:new URLSearchParams({data:query}), signal:controller.signal,
                    referrerPolicy:"no-referrer"
                });
                if (!response.ok) throw Error();
                const data = await response.json();
                if (data.remark) throw Error();
                const places = data.elements.map(item => {
                    const point = item.center || item;
                    return {point, name: item.tags?.name || "Blood donation facility",
                        km: calculateDistance(+a, +b, point.lat, point.lon)};
                }).filter(p => p.km <= 10).sort((x,y) => x.km - y.km);
                external.textContent = places.length + " public blood bank / donation listings within 10 km · " +
                    new Date().toLocaleTimeString() + ". Map coverage may be incomplete.";
                for (const place of places) {
                    const link = document.createElement("a");
                    link.href = directions(place.point.lat, place.point.lon);
                    link.target = "_blank";
                    link.rel = "noreferrer";
                    link.textContent = place.name + " · " + place.km.toFixed(2) + " km ↗";
                    external.append(link);
                }
            } catch {
                if (controller === externalRequest && lat.value) external.textContent =
                    "Public listings unavailable. Try Google Maps or use the BloodNet results below.";
            } finally {
                clearTimeout(timeout);
            }
        };
    }

    const nearby = byId("nearby-search-form");
    if (nearby) setupNearby(nearby);
    else if (byId("locate") && byId("id_longitude")) setupAddress(byId("id_longitude").form);
})();
