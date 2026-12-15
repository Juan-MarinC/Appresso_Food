// Mapa real de domicilios: Leaflet con los mapas de OpenStreetMap (sin llave de API).
// El cliente busca su dirección (Nominatim), usa su ubicación o toca el mapa; el pin se puede arrastrar al punto
// exacto. Cada vez que se mueve, el servidor (POST /api/domicilios/cotizar) dice qué sede lo atiende, por qué ruta
// (Dijkstra) y en cuánto llega. En modo "pedido" el punto y la dirección viajan con el formulario del pedido.
(function () {
    const raiz = document.getElementById("envios");
    if (!raiz || !window.L) return;
    const $ = (id) => document.getElementById(id);
    const modoPedido = raiz.dataset.modo === "pedido";
    const NOMINATIM = "https://nominatim.openstreetmap.org";
    const ZONA = "-75.70,6.36,-75.50,6.10";  // Valle de Aburrá (oeste, norte, este, sur), igual que mapa.ZONA
    const COLOR = { elegida: "#D62B1F", disponible: "#2E7D32", otra: "#9E9E9E" };
    const esc = (t) => String(t).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
    const km = (n) => n.toLocaleString("es-CO", { maximumFractionDigits: 1 });

    const mapa = L.map("envios-mapa", { scrollWheelZoom: false }).setView([6.225, -75.59], 12);
    // Tres capas sin llave de API: OpenStreetMap (la comunidad lo actualiza a diario), calles y satélite de Esri.
    // La que elija la persona se recuerda en su navegador.
    const ESRI = "https://server.arcgisonline.com/ArcGIS/rest/services";
    const capas = {
        "Mapa (OpenStreetMap)": L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19, attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">colaboradores de OpenStreetMap</a>' }),
        "Calles (Esri)": L.tileLayer(`${ESRI}/World_Street_Map/MapServer/tile/{z}/{y}/{x}`, {
            maxZoom: 19, attribution: "Mapa &copy; Esri, HERE, Garmin, USGS, OpenStreetMap" }),
        "Satélite (Esri)": L.tileLayer(`${ESRI}/World_Imagery/MapServer/tile/{z}/{y}/{x}`, {
            maxZoom: 19, attribution: "Imágenes &copy; Esri, Maxar, Earthstar Geographics" }),
    };
    let guardada = null;
    try { guardada = localStorage.getItem("appresso-capa-mapa"); } catch (error) { /* sin almacenamiento: capa por defecto */ }
    (capas[guardada] || capas["Mapa (OpenStreetMap)"]).addTo(mapa);
    L.control.layers(capas, null, { position: "topright" }).addTo(mapa);
    mapa.on("baselayerchange", (e) => { try { localStorage.setItem("appresso-capa-mapa", e.name); } catch (error) { /* no se recuerda */ } });
    // En la portada el mapa empieza en un apartado oculto: al mostrarse hay que recalcular su tamaño.
    new ResizeObserver(() => mapa.invalidateSize()).observe(document.getElementById("envios-mapa"));
    mapa.once("focus", () => mapa.scrollWheelZoom.enable());  // la rueda solo hace zoom después de tocar el mapa

    const icono = (clase, html) => L.divIcon({ className: `envios-icono envios-icono--${clase}`, html, iconSize: [38, 38], iconAnchor: [19, 38], popupAnchor: [0, -34] });
    let datos = null, pin = null, ruta = null, consulta = 0, direccionAuto = true, esperaDireccion = 0;
    const sedesMapa = {};

    function mostrar(html) { $("envios-resultado").innerHTML = html; }

    // --- Sedes, cobertura y (en el dashboard) el grafo de barrios --------------------------------------------
    fetch("/api/domicilios/mapa").then((r) => r.json()).then((d) => {
        datos = d;
        d.sedes.forEach((s) => {
            const circulo = L.circle([s.lat, s.lng], { radius: s.radio_km * 1000, weight: 2, fillOpacity: 0.05, interactive: false }).addTo(mapa);
            const marcador = L.marker([s.lat, s.lng], { icon: icono("sede", "<span>🍔</span>"), title: s.nombre, keyboard: false }).addTo(mapa)
                .bindPopup(`<strong>${esc(s.nombre)}</strong><br>${esc(s.direccion)}<br>${esc(s.horario)} · ${s.abierta ? "Abierta" : "Cerrada ahora"}`);
            sedesMapa[s.nombre] = { circulo, marcador };
        });
        if (!modoPedido) dibujarGrafo(d);
        pintarSedes(d.sedes.map((s) => ({ nombre: s.nombre, horario: s.horario, estado: s.abierta ? "abierta" : "cerrada" })));
    });

    function dibujarGrafo(d) {
        d.aristas.forEach((a) => {
            if (!d.nodos[a.origen] || !d.nodos[a.destino]) return;
            L.polyline([d.nodos[a.origen], d.nodos[a.destino]], { color: "#8D6E63", weight: 2, opacity: 0.5, dashArray: "4 6", interactive: false }).addTo(mapa);
        });
        Object.entries(d.nodos).forEach(([nombre, punto]) => {
            L.circleMarker(punto, { radius: 5, color: "#5D4037", weight: 2, fillColor: "#fff", fillOpacity: 1 }).addTo(mapa).bindTooltip(nombre);
        });
    }

    // Lista de sedes con su estado para este punto; en el mapa la que atiende queda en rojo y las otras en gris.
    function pintarSedes(sedes) {
        const textos = {
            abierta: () => "Abierta ahora",
            disponible: (s) => s.elegida ? `Te atiende · ~${s.minutos_total} min` : `También llega · ~${s.minutos_total} min`,
            lejos: (s) => `Fuera de su cobertura (${km(s.km_recta)} km)`,
            cerrada: () => "Cerrada en este momento",
        };
        $("envios-sedes").innerHTML = sedes.map((s) => `<li class="envios__sede envios__sede--${s.elegida ? "elegida" : s.estado}">
            <span class="envios__sede-nombre">🍔 ${esc(s.nombre)}</span>
            <span class="envios__sede-estado">${esc(textos[s.estado](s))}</span>
            <small>Horario ${esc(s.horario)}</small></li>`).join("");
        sedes.forEach((s) => {
            const capa = sedesMapa[s.nombre];
            if (!capa) return;
            const color = s.elegida ? COLOR.elegida : s.estado === "disponible" || s.estado === "abierta" ? COLOR.disponible : COLOR.otra;
            capa.circulo.setStyle({ color, fillColor: color, fillOpacity: s.elegida ? 0.12 : 0.04, dashArray: s.estado === "cerrada" ? "6 6" : null });
        });
    }

    // La ruta de Dijkstra sobre el mapa: sede → barrios intermedios → punto del cliente. El barrio de destino no se
    // dibuja: es solo el nodo más cercano al punto y pasar por su centro parecería un desvío.
    function dibujarRuta(r, punto) {
        if (ruta) ruta.remove();
        ruta = null;
        if (!r.ok || !datos) return;
        const sede = datos.sedes.find((s) => s.nombre === r.sede);
        const puntos = [[sede.lat, sede.lng], ...r.ruta.slice(1, -1).map((n) => datos.nodos[n]).filter(Boolean), [punto.lat, punto.lng]];
        ruta = L.polyline(puntos, { color: COLOR.elegida, weight: 5, opacity: 0.85, dashArray: "10 8", interactive: false }).addTo(mapa);
        mapa.fitBounds(ruta.getBounds(), { padding: [40, 40], maxZoom: 16 });
    }

    function tarjeta(r) {
        if (!r.ok) {
            return `<div class="envio envio--no"><p class="envio__titulo">No llegamos a ese punto</p><p>${esc(r.mensaje)}</p></div>`;
        }
        const camino = [r.sede, ...r.ruta.slice(1), "📍 tu dirección"].map(esc).join(" → ");
        return `<div class="envio">
            <p class="envio__sede">Te atiende <strong>${esc(r.sede)}</strong></p>
            <p class="envio__tiempo"><strong>~${r.minutos_total} min</strong><span>${r.preparacion_min} de preparación + ${r.minutos_camino} en camino</span></p>
            <p class="envio__detalle">${km(r.distancia_km)} km por la ruta más corta · barrio ${esc(r.barrio)}</p>
            <p class="envio__camino">${camino}</p></div>`;
    }

    async function cotizar(punto) {
        const n = ++consulta;
        mostrar('<p class="envios__vacio">Buscando la sede que llega más rápido…</p>');
        let r;
        try {
            const respuesta = await fetch("/api/domicilios/cotizar", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ lat: punto.lat, lng: punto.lng }),
            });
            r = await respuesta.json();
        } catch (error) {
            if (n === consulta) mostrar('<div class="envio envio--no"><p>No pudimos calcular el envío. Revisa tu conexión e inténtalo de nuevo.</p></div>');
            return;
        }
        if (n !== consulta) return;  // respuesta vieja: el pin ya se movió
        pintarSedes(r.sedes || []);
        dibujarRuta(r, punto);
        mostrar(tarjeta(r));
        if (modoPedido) {
            $("envios-lat").value = r.ok ? punto.lat.toFixed(6) : "";
            $("envios-lng").value = r.ok ? punto.lng.toFixed(6) : "";
            resumen(r);
        }
    }

    function marcar(punto, centrar) {
        if (!pin) {
            pin = L.marker(punto, { draggable: true, autoPan: true, icon: icono("cliente", "<span>📍</span>"), title: "Punto de entrega" }).addTo(mapa);
            pin.on("dragend", () => marcar(pin.getLatLng(), false));
        } else {
            pin.setLatLng(punto);
        }
        if (centrar) mapa.setView(punto, 16);
        if (modoPedido) {
            elegirDomicilio();
            clearTimeout(esperaDireccion);
            esperaDireccion = setTimeout(() => direccionDe(pin.getLatLng()), 900);  // Nominatim pide máximo 1 consulta por segundo
        }
        cotizar(L.latLng(punto));
    }

    mapa.on("click", (e) => marcar(e.latlng, false));

    // --- Buscar una dirección y "mi ubicación" -----------------------------------------------------------------
    $("envios-buscar").addEventListener("submit", async (e) => {
        e.preventDefault();
        const q = $("envios-q").value.trim();
        const lista = $("envios-resultados");
        if (q.length < 3) return;
        lista.hidden = false;
        lista.innerHTML = "<li>Buscando…</li>";
        const params = new URLSearchParams({ q, format: "jsonv2", limit: "5", countrycodes: "co", "accept-language": "es", viewbox: ZONA, bounded: "1" });
        try {
            const resultados = await (await fetch(`${NOMINATIM}/search?${params}`)).json();
            lista.innerHTML = resultados.length ? "" : "<li>No encontramos esa dirección. Prueba con el barrio o márcala en el mapa.</li>";
            resultados.forEach((res) => {
                const li = document.createElement("li");
                const boton = Object.assign(document.createElement("button"), { type: "button", textContent: res.display_name });
                boton.addEventListener("click", () => {
                    lista.hidden = true;
                    if (modoPedido && direccionAuto) $("envios-direccion").value = res.display_name.split(",").slice(0, 3).join(",");
                    marcar(L.latLng(Number(res.lat), Number(res.lon)), true);
                });
                li.append(boton);
                lista.append(li);
            });
        } catch (error) {
            lista.innerHTML = "<li>No pudimos buscar en este momento. Marca el punto en el mapa.</li>";
        }
    });

    $("envios-ubicacion").addEventListener("click", () => {
        if (!navigator.geolocation) return mostrar('<div class="envio envio--no"><p>Tu navegador no comparte la ubicación. Busca tu dirección o márcala en el mapa.</p></div>');
        mostrar('<p class="envios__vacio">Leyendo tu ubicación…</p>');
        navigator.geolocation.getCurrentPosition(
            (p) => marcar(L.latLng(p.coords.latitude, p.coords.longitude), true),
            () => mostrar('<div class="envio envio--no"><p>No pudimos leer tu ubicación. Busca tu dirección o márcala en el mapa.</p></div>'),
            { enableHighAccuracy: true, timeout: 10000 },
        );
    });

    if (!modoPedido) return;

    // --- Modo pedido: dirección automática y conexión con el formulario ---------------------------------------
    $("envios-direccion").addEventListener("input", () => { direccionAuto = !$("envios-direccion").value.trim(); });

    async function direccionDe(punto) {
        if (!direccionAuto) return;  // si el cliente ya la escribió, no se la cambiamos
        const params = new URLSearchParams({ format: "jsonv2", zoom: "18", "accept-language": "es", lat: punto.lat.toFixed(6), lon: punto.lng.toFixed(6) });
        try {
            const a = (await (await fetch(`${NOMINATIM}/reverse?${params}`)).json()).address || {};
            const calle = a.road ? a.road + (a.house_number ? ` # ${a.house_number}` : "") : "";
            const ciudad = (a.city || a.town || a.municipality || "").replace(/^Perímetro Urbano /, "");
            const texto = [calle, a.neighbourhood || a.suburb, ciudad].filter(Boolean).join(", ");
            if (texto && direccionAuto) $("envios-direccion").value = texto;
        } catch (error) { /* sin dirección automática: el cliente la escribe */ }
    }

    // Marcar un punto en el mapa es pedir a domicilio.
    function elegirDomicilio() {
        const radio = document.querySelector('input[name="channel"][value="domicilio"]');
        if (radio && !radio.checked) {
            radio.checked = true;
            radio.dispatchEvent(new Event("change", { bubbles: true }));
        }
    }

    function resumen(r) {
        const texto = $("entrega-texto");
        if (!texto) return;
        texto.textContent = r.ok ? `${r.sede} · llega en ~${r.minutos_total} min (${km(r.distancia_km)} km)` : r.mensaje;
        texto.classList.toggle("entrega__texto--no", !r.ok);
    }

    // Sin punto válido o sin dirección, el domicilio no se envía.
    document.getElementById("order-form")?.addEventListener("submit", (e) => {
        if (!document.querySelector('input[name="channel"][value="domicilio"]')?.checked) return;
        if (!$("envios-lat").value) {
            e.preventDefault();
            mostrar('<div class="envio envio--no"><p class="envio__titulo">Falta tu dirección</p><p>Marca en el mapa dónde te llevamos el pedido.</p></div>');
            raiz.scrollIntoView({ behavior: "smooth", block: "start" });
        } else if (!$("envios-direccion").value.trim()) {
            e.preventDefault();
            raiz.scrollIntoView({ behavior: "smooth", block: "start" });
            $("envios-direccion").focus();
        }
    });
})();
