// Mensajes de validación propios para los formularios con data-validar (en lugar de los globos del navegador).
// Revisa los campos antes de que corran los demás manejadores del envío: si algo falta, marca el campo, escribe el
// mensaje debajo y lleva el foco al primero.
(function () {
    function mensaje(campo) {
        const v = campo.validity;
        if (campo.dataset.mensaje && (v.valueMissing || v.patternMismatch || v.typeMismatch)) return campo.dataset.mensaje;
        if (v.valueMissing) return "Completa este campo.";
        if (v.typeMismatch) return campo.type === "email" ? "Escribe un correo válido, como ana@correo.com." : "Revisa el formato.";
        if (v.tooShort) return `Debe tener al menos ${campo.minLength} caracteres.`;
        if (v.rangeUnderflow || v.rangeOverflow) return `Debe estar entre ${campo.min} y ${campo.max}.`;
        return "Revisa este campo.";
    }

    function limpiar(campo) {
        campo.removeAttribute("aria-invalid");
        const caja = campo.closest(".field-group, fieldset") || campo.parentElement;
        caja.querySelector(":scope > .campo-error")?.remove();
    }

    function marcar(campo) {
        const caja = campo.closest(".field-group, fieldset") || campo.parentElement;
        if (caja.querySelector(":scope > .campo-error")) return;
        const error = Object.assign(document.createElement("p"), { className: "campo-error", id: `error-${campo.name || campo.id}`, textContent: mensaje(campo) });
        caja.append(error);
        campo.setAttribute("aria-invalid", "true");
        campo.setAttribute("aria-describedby", error.id);
    }

    document.querySelectorAll("form[data-validar]").forEach((form) => { form.noValidate = true; });

    // En fase de captura: corre antes que los manejadores propios de cada formulario.
    document.addEventListener("submit", (e) => {
        const form = e.target;
        if (!form.matches("form[data-validar]")) return;
        const campos = [...form.elements].filter((c) => c.willValidate);  // incluye los de afuera con form="..."
        campos.forEach(limpiar);
        const invalidos = campos.filter((c) => !c.checkValidity());
        if (!invalidos.length) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        invalidos.forEach(marcar);
        invalidos[0].scrollIntoView({ behavior: "smooth", block: "center" });
        invalidos[0].focus({ preventScroll: true });
    }, true);

    document.addEventListener("input", (e) => {
        if (e.target.getAttribute?.("aria-invalid") === "true" && e.target.checkValidity()) limpiar(e.target);
    });
    document.addEventListener("change", (e) => {
        if (e.target.type === "radio" && e.target.checkValidity()) {
            document.querySelectorAll(`input[name="${e.target.name}"]`).forEach(limpiar);
        }
    });
})();
