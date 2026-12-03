// Tutorial "en video" del kiosko de gestos: una animación por pasos (la mano de Noto Emoji entra con el gesto, la
// barra se llena como al sostenerlo y aparece lo que haría el kiosko) con controles de video. No usa la cámara ni graba nada.
// "Practicar ahora" avisa a gestos.js con el evento tutorial:practicar.
(function () {
    const PASOS = [
        { pose: "combo1", gesto: "1 dedo", titulo: "Elige dónde vas a comer", texto: "1 dedo: comer aquí. 2 dedos: para llevar.", resultado: "🍽️ Comer aquí" },
        { pose: "combo2", gesto: "2 dedos", titulo: "Elige tu combo", texto: "Muestra de 1 a 4 dedos, con el pulgar doblado, y sostén hasta llenar la barra.", resultado: "Combo 2 elegido" },
        { pose: "combo3", gesto: "3 dedos", titulo: "Dinos cuántos", texto: "Baja la mano y vuelve a mostrar de 1 a 4 dedos: esa es la cantidad.", resultado: "3 × Combo 2" },
        { pose: "confirmar", gesto: "Pulgar arriba", titulo: "Agrégalo a tu pedido", texto: "Pulgar arriba agrega el combo. Luego puedes elegir otro.", resultado: "✓ Agregado al pedido" },
        { pose: "confirmar", gesto: "Pulgar arriba otra vez", titulo: "Confirma el pedido", texto: "Cuando termines, pulgar arriba otra vez envía tu pedido a cocina.", resultado: "🎉 Pedido enviado" },
        { pose: "cancelar", gesto: "Puño", titulo: "¿Te equivocaste?", texto: "Puño cerrado cancela el combo elegido o quita el último del pedido.", resultado: "↩ Quitado" },
        { pose: "ayuda", gesto: "Palma abierta", titulo: "¿Necesitas ayuda?", texto: "Palma abierta durante 3 segundos avisa a un empleado.", resultado: "🖐️ Ya viene un empleado" },
    ];
    const MS_CAMBIO = 700, MS_RESULTADO = 1900;
    const msSostener = (p) => (p.pose === "ayuda" ? 2800 : 1700);  // la ayuda pide más tiempo, como en el kiosko
    const duracion = (p) => MS_CAMBIO + msSostener(p) + MS_RESULTADO;
    const $ = (id) => document.getElementById(id);
    const dialogo = $("tutorial");
    if (!dialogo) return;
    const mano = dialogo.querySelector(".mano");
    let paso = 0, t = 0, reproduciendo = false, ultimo = 0, cuadro = 0;
    // La imagen de cada gesto se toma de la lista de la práctica, que ya trae una por pose.
    const imagen = (pose) => document.querySelector(`#practica-retos [data-reto="${pose}"] img`).getAttribute("src");

    const segmentos = PASOS.map((p, i) => {
        const b = document.createElement("button");
        b.type = "button";
        b.className = "tutorial__segmento";
        b.setAttribute("aria-label", `Paso ${i + 1}: ${p.titulo}`);
        b.append(document.createElement("span"));
        b.addEventListener("click", () => { irA(i); reproducir(); });
        $("tutorial-linea").append(b);
        return b;
    });

    // Con "Leer en voz alta" activo en el kiosko, cada paso también se lee.
    function leer(texto) {
        if ($("acc-voz")?.getAttribute("aria-pressed") !== "true" || !window.speechSynthesis) return;
        speechSynthesis.cancel();
        const frase = new SpeechSynthesisUtterance(texto);
        frase.lang = "es-CO";
        speechSynthesis.speak(frase);
    }

    function irA(i) {
        paso = Math.max(0, Math.min(PASOS.length - 1, i));
        t = 0;
        const p = PASOS[paso];
        $("tutorial-numero").textContent = `Paso ${paso + 1} de ${PASOS.length}`;
        $("tutorial-paso-titulo").textContent = p.titulo;
        $("tutorial-paso-texto").textContent = p.texto;
        $("tutorial-gesto").textContent = p.gesto;
        $("tutorial-resultado").textContent = p.resultado;
        mano.src = imagen(p.pose);
        mano.classList.remove("mano--entra");
        void mano.offsetWidth;  // reinicia la animación de entrada aunque el gesto se repita
        mano.classList.add("mano--entra");
        dialogo.classList.remove("tutorial--fin");
        leer(`${p.titulo}. ${p.texto}`);
        pintar();
    }

    // Todo sale del tiempo t del paso: entra la mano, se sostiene el gesto (la barra se llena) y al final el resultado.
    function pintar() {
        const p = PASOS[paso];
        const sostenido = Math.max(0, Math.min(1, (t - MS_CAMBIO) / msSostener(p)));
        $("tutorial-barra").style.width = `${Math.round(sostenido * 100)}%`;
        dialogo.classList.toggle("tutorial--sosteniendo", t >= MS_CAMBIO && sostenido < 1 && reproduciendo);
        dialogo.classList.toggle("tutorial--hecho", sostenido >= 1);
        segmentos.forEach((s, i) => {
            s.firstChild.style.width = i < paso ? "100%" : i > paso ? "0%" : `${Math.min(100, (t / duracion(p)) * 100)}%`;
            s.setAttribute("aria-current", i === paso ? "step" : "false");
        });
    }

    function avanzar(ahora) {
        if (!reproduciendo) return;
        t += ahora - ultimo;
        ultimo = ahora;
        if (t >= duracion(PASOS[paso])) {
            if (paso === PASOS.length - 1) return terminar();
            irA(paso + 1);
        }
        pintar();
        cuadro = requestAnimationFrame(avanzar);
    }

    function botonPlay() {
        $("tutorial-play").textContent = dialogo.classList.contains("tutorial--fin") ? "↻ Ver otra vez" : reproduciendo ? "⏸ Pausar" : "▶ Reproducir";
    }

    function reproducir() {
        if (dialogo.classList.contains("tutorial--fin")) irA(0);
        if (!reproduciendo) {
            reproduciendo = true;
            ultimo = performance.now();
            cuadro = requestAnimationFrame(avanzar);
        }
        botonPlay();
    }

    function pausar() {
        reproduciendo = false;
        cancelAnimationFrame(cuadro);
        pintar();  // en pausa la mano deja de temblar
        botonPlay();
    }

    function terminar() {
        t = duracion(PASOS[paso]);
        pintar();
        dialogo.classList.add("tutorial--fin");
        pausar();
        leer("Listo. Ahora practica: la práctica no cuenta para tu pedido.");
    }

    document.querySelectorAll(".abrir-tutorial").forEach((b) => b.addEventListener("click", () => {
        dialogo.showModal();
        irA(0);
        reproducir();
    }));
    $("tutorial-play").addEventListener("click", () => (reproduciendo ? pausar() : reproducir()));
    $("tutorial-anterior").addEventListener("click", () => { irA(paso - 1); reproducir(); });
    $("tutorial-siguiente").addEventListener("click", () => (paso === PASOS.length - 1 ? terminar() : (irA(paso + 1), reproducir())));
    $("tutorial-cerrar").addEventListener("click", () => dialogo.close());
    $("tutorial-practicar").addEventListener("click", () => {
        dialogo.close();
        document.dispatchEvent(new CustomEvent("tutorial:practicar"));
    });
    dialogo.addEventListener("close", () => {
        pausar();
        if (window.speechSynthesis) speechSynthesis.cancel();
    });
})();
