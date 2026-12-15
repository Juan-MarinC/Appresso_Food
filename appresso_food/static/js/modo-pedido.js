// Apartados del pedido en la portada: "Recoger en una sede" (sede y hora en que pasa) o "Domicilio" (mapa de
// envios.js). Los radios viven fuera del formulario y llegan a él con form="order-form".
(function () {
    const $ = (id) => document.getElementById(id);
    const radios = [...document.querySelectorAll('input[name="channel"]')];
    const sedes = [...document.querySelectorAll('input[name="sede"]')];
    const select = $("recoger-a");
    if (!radios.length || !select) return;
    const esDomicilio = () => radios.find((r) => r.checked)?.value === "domicilio";

    function mostrarModo() {
        const domicilio = esDomicilio();
        $("panel-recoger").hidden = domicilio;
        $("domicilios").hidden = !domicilio;
        $("recoger-texto").hidden = domicilio;
        $("entrega-texto").hidden = !domicilio;
    }

    // Las horas de cada sede vienen del servidor (mapa.sedes_recogida); "lo antes posible" solo si está abierta.
    function llenarHoras() {
        const sede = sedes.find((s) => s.checked);
        select.innerHTML = "";
        if (sede) {
            if (sede.dataset.pronto) select.append(new Option(`Lo antes posible (lista hacia las ${sede.dataset.pronto})`, ""));
            JSON.parse(sede.dataset.horas).forEach(([valor, texto]) => select.append(new Option(`A las ${texto}`, valor)));
        }
        resumir();
    }

    function resumir() {
        const sede = sedes.find((s) => s.checked);
        const opcion = select.selectedOptions[0];
        $("recoger-texto").textContent = !sede || !opcion ? "Elige la sede donde recoges tu pedido."
            : `Recoges en ${sede.value} ${opcion.value ? opcion.textContent.toLowerCase() : `hacia las ${sede.dataset.pronto}`}.`;
    }

    // "Ver cobertura" (#domicilios) abre el apartado de domicilio.
    function desdeEnlace() {
        if (location.hash !== "#domicilios") return;
        radios.find((r) => r.value === "domicilio").checked = true;
        mostrarModo();
        $("domicilios").scrollIntoView({ behavior: "smooth", block: "start" });
    }

    radios.forEach((r) => r.addEventListener("change", mostrarModo));
    sedes.forEach((s) => s.addEventListener("change", llenarHoras));
    select.addEventListener("change", resumir);
    window.addEventListener("hashchange", desdeEnlace);
    $("order-form").addEventListener("submit", (e) => {
        if (esDomicilio() || sedes.some((s) => s.checked)) return;
        e.preventDefault();
        $("panel-recoger").scrollIntoView({ behavior: "smooth", block: "start" });
    });
    llenarHoras();
    mostrarModo();
    desdeEnlace();
})();
