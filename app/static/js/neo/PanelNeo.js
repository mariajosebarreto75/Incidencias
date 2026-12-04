// =====================================
// UTILIDADES
// =====================================

function setField(id, value) {
    const el = document.getElementById(id);
    if (el) el.value = value;
}

function limpiarCamposAuto() {
    const selOrden = document.getElementById("orden_trabajo");
    if (selOrden) selOrden.innerHTML = '<option value="">— Seleccione recurso primero —</option>';
    setField("tipo_actividad", "");
    setField("placa",          "");
    setField("tipo_cuadrilla", "");
    setField("meta",           "");
    const placaEl = document.getElementById("placa");
    if (placaEl) {
        placaEl.readOnly    = true;
        placaEl.placeholder = "Automático";
        placaEl.style.background = "";
        placaEl.style.border = "";
    }
    const badge = document.getElementById("placaBadge");
    if (badge) { badge.textContent = "Auto"; badge.style.background = ""; badge.style.color = ""; }
    _resetTipoCuadrillaAuto();
}

function _resetTipoCuadrillaAuto() {
    const tcEl = document.getElementById("tipo_cuadrilla");
    const tcBadge = document.getElementById("tipoCuadrillaBadge");
    if (tcEl) {
        tcEl.readOnly    = true;
        tcEl.placeholder = "Automático";
        tcEl.style.background = "";
        tcEl.style.border = "";
    }
    if (tcBadge) { tcBadge.textContent = "Auto"; tcBadge.style.background = ""; tcBadge.style.color = ""; }
}

function limpiarContrato() {
    const sel = document.getElementById("contrato");
    sel.innerHTML = '<option value="">— Seleccione un contrato —</option>';
    sel.disabled  = true;
    limpiarRecurso();
}

function limpiarRecurso() {
    document.getElementById("recurso").innerHTML =
        '<option value="">— Seleccione un recurso —</option>';
    limpiarCamposAuto();
}

function mostrarAlerta(mensaje, tipo) {
    const el = document.getElementById("rptAlerta");
    if (!el) return;
    el.innerHTML =
        `<div class="alert alert-${tipo} alert-dismissible fade show" role="alert">
            <i class="bi bi-exclamation-triangle-fill me-2"></i>${mensaje}
            <button type="button" class="btn-close" data-bs-dismiss="alert"></button>
         </div>`;
    window.scrollTo({ top: 0, behavior: "smooth" });
}

function limpiarAlerta() {
    const el = document.getElementById("rptAlerta");
    if (el) el.innerHTML = "";
}

// =====================================
// CARGAR CONTRATOS (por fecha desde distribución)
// =====================================

async function cargarContratos() {
    const fecha = document.getElementById("fecha_reporte").value;
    limpiarContrato();
    // Validar que la fecha sea completa (formato YYYY-MM-DD con año de 4 dígitos)
    if (!fecha || !/^\d{4}-\d{2}-\d{2}$/.test(fecha)) return;

    try {
        const resp   = await fetch("/neo/contratos-distribucion?fecha=" + fecha);
        const lista  = await resp.json();
        const sel    = document.getElementById("contrato");

        if (lista.length === 0) {
            sel.innerHTML =
                '<option value="">— Sin distribución para esa fecha —</option>';
            mostrarAlerta(
                "No hay distribución operativa cargada para esa fecha.",
                "warning"
            );
            return;
        }

        limpiarAlerta();
        sel.disabled = false;
        lista.forEach(function(c) {
            const opt = document.createElement("option");
            opt.value = c; opt.textContent = c;
            sel.appendChild(opt);
        });

    } catch (err) {
        console.error(err);
    }
}

// =====================================
// CARGAR RECURSOS (fecha + contrato)
// =====================================

async function cargarRecursos() {

    const fecha    = document.getElementById("fecha_reporte").value;
    const contrato = document.getElementById("contrato").value;

    limpiarRecurso();

    if (!fecha || !contrato) return;

    try {

        const params    = new URLSearchParams({ fecha, contrato });
        const respuesta = await fetch("/neo/recursos?" + params);
        const lista     = await respuesta.json();

        const sel = document.getElementById("recurso");

        if (lista.length === 0) {
            sel.innerHTML =
                '<option value="">— Sin recursos para esa fecha y contrato —</option>';
            mostrarAlerta(
                "No se encontraron recursos en la distribución operativa " +
                "para la fecha y contrato seleccionados.",
                "warning"
            );
            return;
        }

        limpiarAlerta();

        lista.forEach(function (r) {
            const opt = document.createElement("option");
            opt.value       = r;
            opt.textContent = r;
            sel.appendChild(opt);
        });

    } catch (err) {
        console.error(err);
    }

}

// =====================================
// CARGAR DATOS OPERATIVOS (+ recurso)
// =====================================

async function cargarDatosOperativos() {

    const fecha    = document.getElementById("fecha_reporte").value;
    const contrato = document.getElementById("contrato").value;
    const recurso  = document.getElementById("recurso").value;

    limpiarCamposAuto();

    if (!fecha || !contrato || !recurso) return;

    try {

        const params    = new URLSearchParams({ fecha, contrato, recurso });
        const respuesta = await fetch("/neo/datos-operativos?" + params);
        const datos     = await respuesta.json();

        if (!datos.success) {
            mostrarAlerta(
                "No se encontraron órdenes de trabajo para la combinación seleccionada.",
                "warning"
            );
            return;
        }

        limpiarAlerta();

        // Guardar metas del contrato para lookup manual de tipo_cuadrilla
        window._metasContrato = datos.metas || {};

        const selOrden = document.getElementById("orden_trabajo");
        selOrden.innerHTML = '<option value="">— Seleccione una orden —</option>';

        const naOpt = document.createElement("option");
        naOpt.value                  = "NA";
        naOpt.textContent            = "NA";
        naOpt.dataset.tipoActividad  = "NA";
        naOpt.dataset.tipoCuadrilla  = "";
        naOpt.dataset.placa          = "";
        naOpt.dataset.meta           = "";
        selOrden.appendChild(naOpt);

        datos.ordenes.forEach(function (o) {
            if (!o.orden_trabajo || o.orden_trabajo === "NA") {
                naOpt.dataset.tipoActividad = o.tipo_actividad || "NA";
                naOpt.dataset.tipoCuadrilla = o.tipo_cuadrilla || "";
                naOpt.dataset.placa         = o.placa          || "";
                naOpt.dataset.meta          = o.meta           || "";
                return;
            }
            const opt = document.createElement("option");
            opt.value                  = o.orden_trabajo;
            opt.textContent            = o.orden_trabajo;
            opt.dataset.tipoActividad  = o.tipo_actividad;
            opt.dataset.tipoCuadrilla  = o.tipo_cuadrilla;
            opt.dataset.placa          = o.placa;
            opt.dataset.meta           = o.meta;
            selOrden.appendChild(opt);
        });

        const totalOrdenes = selOrden.options.length - 1;
        if (totalOrdenes === 1) {
            selOrden.selectedIndex = 1;
            selOrden.dispatchEvent(new Event("change"));
        }

    } catch (err) {
        console.error(err);
    }

}

// =====================================
// LISTENERS: FECHA, CONTRATO, RECURSO
// =====================================

// Escuchar tanto "change" como "input" para que funcione al escribir la fecha directamente
document.getElementById("fecha_reporte")
    .addEventListener("change", cargarContratos);
document.getElementById("fecha_reporte")
    .addEventListener("input", cargarContratos);

document.getElementById("contrato")
    .addEventListener("change", cargarRecursos);

document.getElementById("recurso")
    .addEventListener("change", cargarDatosOperativos);

document.getElementById("orden_trabajo")
    .addEventListener("change", function () {
        const placaEl = document.getElementById("placa");
        const opt = this.options[this.selectedIndex];
        if (!opt || !opt.value) {
            setField("tipo_actividad", "");
            setField("placa",          "");
            setField("tipo_cuadrilla", "");
            setField("meta",           "");
            placaEl.readOnly = true;
            placaEl.placeholder = "Automático";
            placaEl.style.background = "";
            return;
        }
        const tipoAct = (opt.dataset.tipoActividad || "").trim();
        const otVal   = (opt.value || "").trim().toUpperCase();
        const esNA    = otVal === "NA" || tipoAct === "" || tipoAct.toUpperCase() === "NA"
                        || tipoAct.toLowerCase() === "no aplica";

        setField("tipo_actividad", esNA ? "" : tipoAct);
        setField("tipo_cuadrilla", opt.dataset.tipoCuadrilla || "");
        setField("meta",           opt.dataset.meta           || "");

        // Cuando OT es NA y no hay tipo_cuadrilla automático, habilitar entrada manual
        const tcEl    = document.getElementById("tipo_cuadrilla");
        const tcBadge = document.getElementById("tipoCuadrillaBadge");
        if (esNA && !(opt.dataset.tipoCuadrilla || "").trim()) {
            if (tcEl) {
                tcEl.readOnly    = false;
                tcEl.placeholder = "Ingrese tipo de cuadrilla manualmente";
                tcEl.style.background = "#fffbe6";
                tcEl.style.border = "1.5px solid #f5a623";
                tcEl.focus();
            }
            if (tcBadge) { tcBadge.textContent = "Manual"; tcBadge.style.background = "#f5a623"; tcBadge.style.color = "#fff"; }
        } else {
            _resetTipoCuadrillaAuto();
        }

        // Si es SEDE + Salida tardía, la meta se calcula con los campos de SEDE
        if (typeof _calcularMetaSede === "function") _calcularMetaSede();

        const badge = document.getElementById("placaBadge");
        if (esNA) {
            // Orden/actividad NA → placa editable manualmente
            setField("placa", "");
            placaEl.readOnly    = false;
            placaEl.placeholder = "Ingrese la placa manualmente";
            placaEl.style.background = "#fffbe6";
            placaEl.style.border = "1.5px solid #f5a623";
            if (badge) { badge.textContent = "Manual"; badge.style.background = "#f5a623"; badge.style.color = "#fff"; }
            placaEl.focus();
        } else {
            setField("placa", opt.dataset.placa || "");
            placaEl.readOnly    = true;
            placaEl.placeholder = "Automático";
            placaEl.style.background = "";
            placaEl.style.border = "";
            if (badge) { badge.textContent = "Auto"; badge.style.background = ""; badge.style.color = ""; }
        }
    });

// Buscar meta al escribir tipo_cuadrilla manualmente (lookup local)
(function () {
    const tcEl = document.getElementById("tipo_cuadrilla");
    if (!tcEl) return;
    tcEl.addEventListener("input", function () {
        if (this.readOnly) return;
        const val = this.value.trim().toLowerCase();
        const metas = window._metasContrato || {};
        const meta = metas[val] || "";
        setField("meta", meta);
        determinarImpacto();
    });
})();

// =====================================
// CONTADOR DE CARACTERES
// =====================================

const obsArea  = document.getElementById("observacion");
const charCount = document.getElementById("charCount");

if (obsArea) {
    obsArea.addEventListener("input", function () {
        charCount.textContent = this.value.length + " caracteres";
    });
}

// =====================================
// DURACIÓN (HH:MM:SS)
// =====================================

function calcularDuracion() {

    const inicio = document.getElementById("hora_inicio").value;
    const fin    = document.getElementById("hora_fin").value;
    const chip   = document.getElementById("duracion_display");

    if (!inicio || !fin) {
        chip.textContent = "—";
        document.getElementById("duracion").value = "";
        const ha = document.getElementById("horas_afectadas");
        if (ha) ha.value = "";
        setField("impacto", "");
        return;
    }

    const inicioDate = new Date(`1970-01-01T${inicio}`);
    const finDate    = new Date(`1970-01-01T${fin}`);
    let   diferencia = (finDate - inicioDate) / 1000;

    if (diferencia < 0) {
        // Turno nocturno que cruza medianoche (ej. 23:37 → 00:22)
        diferencia += 86400;
    }

    const horas    = Math.floor(diferencia / 3600);
    diferencia    %= 3600;
    const minutos  = Math.floor(diferencia / 60);
    const segundos = Math.floor(diferencia % 60);

    const formato =
        String(horas).padStart(2, "0") + ":" +
        String(minutos).padStart(2, "0") + ":" +
        String(segundos).padStart(2, "0");

    chip.textContent = formato;
    document.getElementById("duracion").value = formato;

    const totalMinutos = horas * 60 + minutos + segundos / 60;

    const ha = document.getElementById("horas_afectadas");
    if (ha) ha.value = (totalMinutos / 60).toFixed(4);

    determinarImpacto();
    if (typeof _calcularMetaSede === "function") _calcularMetaSede();

}

// =====================================
// IMPACTO (según tipo de incidencia)
// =====================================

function duracionAMinutos(hhmmss) {
    if (!hhmmss) return 0;
    const p = hhmmss.split(":");
    return (parseInt(p[0]) || 0) * 60 + (parseInt(p[1]) || 0);
}

function determinarImpacto() {

    const select = document.getElementById("tipo_incidencia");
    const option = select.options[select.selectedIndex];
    const impactoEl = document.getElementById("impacto");

    impactoEl.classList.remove("impacto-bajo", "impacto-medio", "impacto-alto");

    if (!option || !option.value) {
        impactoEl.value = "";
        return;
    }

    const tipoNombre = (option.dataset.nombre || option.textContent)
        .trim().toLowerCase();

    const duracionMin = duracionAMinutos(
        document.getElementById("duracion").value
    );

    // Fragmentos que garantizan impacto Alto sin importar tildes, mayúsculas ni espacios dobles
    const fragmentosAlto = [
        "fuera de ruta",
        "tiempo muerto",
        "inicio tard",      // cubre "Inicio Tardío labores" e "inicio tardío de labores"
        "salida tard",      // cubre "Salida Tardía" y "salida tardia"
        "finalizaci",       // cubre "Finalización temprana"
        "error en la",
        "mal enrutamiento", "mal  enrutamiento"
    ];

    let impacto = "";

    // Normalizar: minúsculas y colapsar espacios múltiples
    const tipoNorm = tipoNombre.replace(/\s+/g, " ");

    if (fragmentosAlto.some(f => tipoNorm.includes(f))) {
        impacto = "Alto";
    } else if (tipoNorm.includes("excede tiempo")) {
        if      (duracionMin > 0  && duracionMin < 15)  impacto = "Bajo";
        else if (duracionMin >= 15 && duracionMin < 25)  impacto = "Medio";
        else if (duracionMin >= 25)                      impacto = "Alto";
    }

    impactoEl.value = impacto;

    if (impacto === "Alto")  impactoEl.classList.add("impacto-alto");
    if (impacto === "Medio") impactoEl.classList.add("impacto-medio");
    if (impacto === "Bajo")  impactoEl.classList.add("impacto-bajo");

    // Afectación económica: (Meta / 7,33 horas/día) × duración_en_horas
    // La meta viene formateada con puntos de miles (ej "2.457.051"), hay que limpiarlos
    const metaStr = (document.getElementById("meta")?.value || "").replace(/\./g, "").replace(",", ".");
    const meta  = parseFloat(metaStr) || 0;
    const afEl  = document.getElementById("afectacion");
    if (afEl) afEl.value = meta > 0 ? ((meta / 7.33) * (duracionMin / 60)).toFixed(2) : "";

}

document.getElementById("hora_inicio")
    .addEventListener("input", calcularDuracion);
document.getElementById("hora_fin")
    .addEventListener("input", calcularDuracion);

// Permite pegar horas en formato HH:MM:SS o HH:MM desde plataformas externas
function parsearHoraPegada(texto) {
    const limpio = texto.trim();
    // Acepta HH:MM:SS, HH:MM, H:MM, H:MM:SS
    const m = limpio.match(/^(\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if (!m) return null;
    const hh = m[1].padStart(2, "0");
    const mm = m[2].padStart(2, "0");
    const ss = (m[3] || "00").padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
}

["hora_inicio", "hora_fin"].forEach(function(id) {
    document.getElementById(id).addEventListener("paste", function(e) {
        e.preventDefault();
        const texto = (e.clipboardData || window.clipboardData).getData("text");
        const hora  = parsearHoraPegada(texto);
        if (hora) {
            this.value = hora;
            this.dispatchEvent(new Event("input"));
        } else {
            // Si el formato no es reconocido, dejar que el usuario vea qué pegó
            this.value = "";
        }
    });
});
document.getElementById("tipo_incidencia")
    .addEventListener("change", determinarImpacto);

// ---- Copiar hora al portapapeles (input type="time" no permite seleccionar texto) ----
function copiarTexto(texto) {
    if (navigator.clipboard && window.isSecureContext) {
        return navigator.clipboard.writeText(texto);
    }
    const temp = document.createElement("textarea");
    temp.value = texto;
    temp.style.position = "fixed";
    temp.style.opacity = "0";
    document.body.appendChild(temp);
    temp.focus();
    temp.select();
    document.execCommand("copy");
    document.body.removeChild(temp);
    return Promise.resolve();
}

[["btnCopyHoraInicio", "hora_inicio"], ["btnCopyHoraFin", "hora_fin"]].forEach(function ([btnId, inputId]) {
    const btn   = document.getElementById(btnId);
    const input = document.getElementById(inputId);
    if (!btn || !input) return;

    btn.addEventListener("click", function () {
        if (!input.value) return;
        copiarTexto(input.value).then(function () {
            const icono = btn.querySelector("i");
            btn.classList.add("copiado");
            icono.className = "bi bi-clipboard-check";
            setTimeout(function () {
                btn.classList.remove("copiado");
                icono.className = "bi bi-clipboard";
            }, 1200);
        });
    });
});

// =====================================
// SUBIR EVIDENCIA AL SERVIDOR
// =====================================

async function subirEvidencia(numero) {

    const inputEl  = document.getElementById(`evidencia_${numero}`);
    const rutaEl   = document.getElementById(`ruta_evidencia_${numero}`);
    const prevEl   = document.getElementById(`prev${numero}`);
    const phEl     = document.getElementById(`placeholder${numero}`);
    const spinEl   = document.getElementById(`spinner${numero}`);
    const estadoEl = document.getElementById(`estado${numero}`);

    const archivo = inputEl.files[0];
    if (!archivo) return;

    // Validación cliente: tipo antes de subir
    const TIPOS_OK  = ["image/jpeg", "image/png", "image/webp", "image/gif"];
    if (!TIPOS_OK.includes(archivo.type)) {
        estadoEl.className = "upload-estado mt-1 err";
        estadoEl.innerHTML = '<i class="bi bi-exclamation-circle-fill me-1"></i>Solo se permiten imágenes JPG, PNG o WEBP.';
        inputEl.value = "";
        return;
    }

    // Mostrar spinner
    spinEl.classList.remove("d-none");
    estadoEl.className = "upload-estado mt-1";
    estadoEl.textContent = "Procesando imagen…";

    // Comprimir la imagen en canvas antes de subir (máx 2000px, calidad 0.85)
    let archivoFinal = archivo;
    const MAX_DIM = 2000;
    const MAX_BYTES_COMPRESS = 2 * 1024 * 1024; // comprimir si > 2 MB
    if (archivo.type !== "image/gif" && archivo.size > MAX_BYTES_COMPRESS) {
        try {
            archivoFinal = await new Promise((resolve, reject) => {
                const img = new Image();
                const url = URL.createObjectURL(archivo);
                img.onload = () => {
                    URL.revokeObjectURL(url);
                    let { width, height } = img;
                    if (width > MAX_DIM || height > MAX_DIM) {
                        const ratio = Math.min(MAX_DIM / width, MAX_DIM / height);
                        width = Math.round(width * ratio);
                        height = Math.round(height * ratio);
                    }
                    const canvas = document.createElement("canvas");
                    canvas.width = width;
                    canvas.height = height;
                    canvas.getContext("2d").drawImage(img, 0, 0, width, height);
                    canvas.toBlob(blob => {
                        if (!blob) { resolve(archivo); return; }
                        resolve(new File([blob], archivo.name.replace(/\.[^.]+$/, ".jpg"), { type: "image/jpeg" }));
                    }, "image/jpeg", 0.85);
                };
                img.onerror = () => { URL.revokeObjectURL(url); resolve(archivo); };
                img.src = url;
            });
        } catch(e) {
            archivoFinal = archivo; // si falla, subir original
        }
    }

    // Verificar tamaño final tras compresión
    const MAX_BYTES = 20 * 1024 * 1024;
    if (archivoFinal.size > MAX_BYTES) {
        spinEl.classList.add("d-none");
        estadoEl.className = "upload-estado mt-1 err";
        const mb = (archivoFinal.size / 1024 / 1024).toFixed(1);
        estadoEl.innerHTML = `<i class="bi bi-exclamation-circle-fill me-1"></i>La imagen pesa ${mb} MB incluso comprimida — redúzcala manualmente.`;
        inputEl.value = "";
        return;
    }

    estadoEl.textContent = "";

    const formData = new FormData();
    formData.append("archivo", archivoFinal);

    try {

        const resp = await fetch("/neo/subir-evidencia", {
            method: "POST",
            body:   formData
        });

        // nginx puede devolver 413 como HTML — manejar antes de parsear JSON
        if (resp.status === 413) {
            throw new Error("La imagen es demasiado grande para el servidor (máx 20 MB).");
        }
        if (!resp.ok && resp.status !== 400) {
            throw new Error(`Error del servidor (${resp.status}).`);
        }

        const resultado = await resp.json();

        if (resultado.success) {

            rutaEl.value = resultado.ruta;

            // Vista previa
            prevEl.src = resultado.url;
            prevEl.classList.add("visible");
            if (phEl) phEl.style.display = "none";

            estadoEl.className   = "upload-estado mt-1 ok";
            estadoEl.innerHTML   =
                `<i class="bi bi-check-circle-fill me-1"></i>Subida correctamente`;

        } else {

            rutaEl.value = "";
            estadoEl.className   = "upload-estado mt-1 err";
            estadoEl.innerHTML   =
                `<i class="bi bi-exclamation-circle-fill me-1"></i>${resultado.mensaje}`;

        }

    } catch (err) {

        rutaEl.value = "";
        estadoEl.className   = "upload-estado mt-1 err";
        estadoEl.innerHTML   = `<i class="bi bi-exclamation-circle-fill me-1"></i>${err.message || "Error al subir la imagen."}`;

    } finally {

        spinEl.classList.add("d-none");

    }

}

// Listeners de file inputs
document.getElementById("evidencia_1")
    .addEventListener("change", () => subirEvidencia(1));
document.getElementById("evidencia_2")
    .addEventListener("change", () => subirEvidencia(2));

// Drag & drop
document.querySelectorAll(".upload-area").forEach(function (area) {

    area.addEventListener("dragover", function (e) {
        e.preventDefault();
        area.classList.add("drag-over");
    });

    area.addEventListener("dragleave", function () {
        area.classList.remove("drag-over");
    });

    area.addEventListener("drop", function (e) {
        e.preventDefault();
        area.classList.remove("drag-over");
        const fileInput = area.querySelector("input[type=file]");
        if (fileInput && e.dataTransfer.files.length) {
            fileInput.files = e.dataTransfer.files;
            fileInput.dispatchEvent(new Event("change"));
        }
    });

});

// =====================================
// LÓGICA CAMPOS SEDE (Salida tardía)
// =====================================

const _RECURSOS_SEDE = new Set([
    "SEDE CUCUTA", "SEDE BUCARAMANGA", "SEDE BARRANCABERMEJA",
    "SEDE OYMM CHAPARRAL", "SEDE OYMM ESPINAL",
    "SEDE MTTO CHAPARRAL", "SEDE MTTO ESPINAL",
    "SEDE BUGA", "SEDE TULUA", "SEDE ZARZAL", "SEDE JAMUNDI"
]);

function _esSedeSalidaTardia() {
    const selTipo = document.getElementById("tipo_incidencia");
    const selRec  = document.getElementById("recurso");
    if (!selTipo || !selRec) return false;
    const tipoNombre = (selTipo.options[selTipo.selectedIndex]?.text || "")
        .toUpperCase().normalize("NFD").replace(/[̀-ͯ]/g, "");
    const recurso = (selRec.options[selRec.selectedIndex]?.text || "").toUpperCase().trim();
    return tipoNombre.includes("SALIDA TARD") && _RECURSOS_SEDE.has(recurso);
}

function _actualizarFilaSede() {
    const fila = document.getElementById("filaSede");
    if (!fila) return;
    if (_esSedeSalidaTardia()) {
        fila.style.removeProperty("display");
    } else {
        fila.style.setProperty("display", "none", "important");
        const nr = document.getElementById("numero_recursos");
        const mp = document.getElementById("meta_promedio");
        if (nr) nr.value = "";
        if (mp) mp.value = "";
    }
}

function _calcularMetaSede() {
    if (!_esSedeSalidaTardia()) return;
    const metaEl = document.getElementById("meta");
    if (!metaEl) return;
    const n = parseFloat(document.getElementById("numero_recursos")?.value) || 0;
    const m = parseFloat(document.getElementById("meta_promedio")?.value)   || 0;
    // Meta total = suma de la meta de cada recurso afectado (n * meta_promedio).
    // La duración NO se aplica aquí: ya se aplica una sola vez más abajo, al calcular
    // la afectación económica ((meta / 7.33) * horas_afectadas). Aplicarla también aquí
    // duplicaba su efecto y aplastaba el resultado para incidencias cortas.
    if (n > 0 && m > 0) {
        metaEl.value = (n * m).toFixed(2);
    }
}

function _limpiarHoras() {
    ["hora_inicio", "hora_fin"].forEach(function(id) {
        const el = document.getElementById(id);
        if (el) el.value = "";
    });
    const chip = document.getElementById("duracion_display");
    if (chip) chip.textContent = "—";
    const hidDur = document.getElementById("duracion");
    if (hidDur) hidDur.value = "";
    const ha = document.getElementById("horas_afectadas");
    if (ha) ha.value = "";
}

// El navegador puede aplicar autocompletado después de DOMContentLoaded,
// por eso se limpian inmediatamente y de nuevo con delay de 400ms.
document.addEventListener("DOMContentLoaded", function () {
    _limpiarHoras();
    setTimeout(_limpiarHoras, 400);

    const selTipo    = document.getElementById("tipo_incidencia");
    const selRecurso = document.getElementById("recurso");
    if (selTipo)    selTipo.addEventListener("change",    _actualizarFilaSede);
    if (selRecurso) selRecurso.addEventListener("change", _actualizarFilaSede);

    const inpNR  = document.getElementById("numero_recursos");
    const inpMP  = document.getElementById("meta_promedio");
    const inpDur = document.getElementById("duracion");
    if (inpNR)  inpNR.addEventListener("input",  _calcularMetaSede);
    if (inpMP)  inpMP.addEventListener("input",  _calcularMetaSede);
    if (inpDur) inpDur.addEventListener("change", _calcularMetaSede);
});

// Cubre el caso del botón Atrás del navegador (bfcache)
window.addEventListener("pageshow", function(e) {
    _limpiarHoras();
    setTimeout(_limpiarHoras, 400);
});

// =====================================
// GUARDAR REPORTE
// =====================================

function _textoOpcion(selectId) {
    const sel = document.getElementById(selectId);
    if (!sel || sel.selectedIndex < 0) return "";
    const opt = sel.options[sel.selectedIndex];
    return opt ? (opt.dataset.nombre || opt.textContent.trim()) : "";
}

document.getElementById("btnGuardarReporte")
.addEventListener("click", async function () {

    const faltantes = [];

    const fechaVal    = document.getElementById("fecha_reporte").value;
    const contratoVal = document.getElementById("contrato").value;
    const recursoVal  = document.getElementById("recurso").value;
    const ordenVal    = document.getElementById("orden_trabajo").value;
    const horaIVal    = document.getElementById("hora_inicio").value;
    const horaFVal    = document.getElementById("hora_fin").value;
    const tipoIncVal  = document.getElementById("tipo_incidencia").value;
    const obsVal      = document.getElementById("observacion").value.trim();
    const ev1Ruta     = document.getElementById("ruta_evidencia_1").value;

    if (!fechaVal)    faltantes.push("Fecha del Reporte");
    if (!contratoVal) faltantes.push("Contrato");
    if (!recursoVal)  faltantes.push("Recurso");
    if (!horaIVal)    faltantes.push("Hora Inicio");
    if (!horaFVal)    faltantes.push("Hora Fin");
    if (!tipoIncVal)  faltantes.push("Tipo de Incidencia");
    if (!obsVal)      faltantes.push("Observación");
    if (!ev1Ruta)     faltantes.push("Evidencia 1 (debe subirse antes de guardar)");

    if (_esSedeSalidaTardia()) {
        if (!document.getElementById("numero_recursos")?.value)
            faltantes.push("Número de Recursos");
        if (!document.getElementById("meta_promedio")?.value)
            faltantes.push("Meta Promedio");
    }

    if (faltantes.length > 0) {
        mostrarAlerta(
            "<strong>Campos requeridos incompletos:</strong> " +
            faltantes.join(", ") + ".",
            "danger"
        );
        return;
    }

    const payload = {
        fecha_reporte:          fechaVal,
        contrato:               contratoVal,
        recurso:                recursoVal,
        orden_trabajo:          ordenVal,
        placa:                  document.getElementById("placa").value,
        tipo_actividad:         document.getElementById("tipo_actividad").value,
        tipo_cuadrilla:         document.getElementById("tipo_cuadrilla").value,
        meta:                   document.getElementById("meta").value,
        hora_inicio:            horaIVal,
        hora_fin:               horaFVal,
        tipo_incidencia:        tipoIncVal,
        tipo_incidencia_nombre: _textoOpcion("tipo_incidencia"),
        parametro_neo:          document.getElementById("parametro_neo").value,
        parametro_neo_nombre:   document.getElementById("parametro_neo").value
                                    ? _textoOpcion("parametro_neo")
                                    : "",
        observacion:            obsVal,
        duracion:               document.getElementById("duracion").value,
        impacto:                document.getElementById("impacto").value,
        horas_afectadas:        document.getElementById("horas_afectadas").value,
        afectacion:             document.getElementById("afectacion")?.value || "",
        evidencia_1:            ev1Ruta,
        evidencia_2:            document.getElementById("ruta_evidencia_2").value || "",
        numero_recursos:        document.getElementById("numero_recursos")?.value || null,
        meta_promedio:          document.getElementById("meta_promedio")?.value   || null
    };

    const btn = document.getElementById("btnGuardarReporte");
    btn.disabled = true;
    btn.innerHTML =
        '<span class="spinner-border spinner-border-sm me-2"></span>Guardando…';

    try {

        const resp     = await fetch("/neo/guardar-reporte", {
            method:  "POST",
            headers: { "Content-Type": "application/json" },
            body:    JSON.stringify(payload)
        });
        const resultado = await resp.json();

        if (resultado.success) {
            mostrarAlerta(
                `<i class="bi bi-check-circle-fill me-2"></i>${resultado.mensaje}`,
                "success"
            );
            // Limpiar formulario después de 2 s
            setTimeout(() => location.reload(), 2000);
        } else {
            mostrarAlerta(resultado.mensaje, "danger");
        }

    } catch (err) {
        mostrarAlerta("Error de conexión al guardar el reporte.", "danger");
    } finally {
        btn.disabled = false;
        btn.innerHTML =
            '<i class="bi bi-floppy2-fill me-2"></i>Guardar Reporte';
    }

});
