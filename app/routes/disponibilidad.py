"""
Módulo Disponibilidad — carga de exportes (Chaparral, Espinal) y Plan Diario NEO,
validación cruzada y cálculo del indicador diario y mensual.
"""
import io
import json
import re
from calendar import monthrange
from datetime import date, datetime, timedelta

import pandas as pd
from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, abort, send_file, jsonify)
from flask_login import login_required, current_user

from app.extensions import db
from app.models.disponibilidad import DispSede, DispDia, DispCarga, DispAlias
from app.services import disponibilidad_service as ds

disp_bp = Blueprint("disponibilidad", __name__, url_prefix="/disponibilidad")

EXTENSIONES = (".xlsx", ".xlsm")
NOMBRE_SEDE = {"CHAPARRAL": "Chaparral", "ESPINAL": "Espinal"}


def _require(permiso):
    if not current_user.tiene_permiso(permiso):
        abort(403)


def _mes_param():
    hoy = date.today()
    txt = request.args.get("mes", f"{hoy.year}-{hoy.month:02d}")
    try:
        anio, mes = int(txt[:4]), int(txt[5:7])
        date(anio, mes, 1)
    except (ValueError, IndexError):
        anio, mes = hoy.year, hoy.month
    return anio, mes


def _mes_con_datos():
    """Mes pedido; si no se pidió y el mes actual aún no tiene días cargados, el último mes con datos."""
    anio, mes = _mes_param()
    if not request.args.get("mes"):
        ini = date(anio, mes, 1)
        if not DispDia.query.filter(DispDia.fecha >= ini).first():
            ultimo = DispDia.query.filter(DispDia.fecha < ini).order_by(DispDia.fecha.desc()).first()
            if ultimo:
                anio, mes = ultimo.fecha.year, ultimo.fecha.month
                flash(f"Este mes todavía no tiene días cargados; se muestra {ultimo.fecha.strftime('%m/%Y')}.",
                      "info")
    return anio, mes


def _contratados():
    return {s.sede: s.recursos_contratados for s in DispSede.query.all()}


# ── resumen mensual ──────────────────────────────────────────────────────────

def resumen_mes(anio: int, mes: int):
    """Arma la tabla diaria y los totales del mes por sede."""
    ultimo = monthrange(anio, mes)[1]
    dias_db = DispDia.query.filter(
        DispDia.fecha >= date(anio, mes, 1), DispDia.fecha <= date(anio, mes, ultimo)
    ).all()
    por_dia = {(d.fecha, d.sede): d for d in dias_db}
    contratados = _contratados()
    hoy = date.today()

    filas = []
    for n in range(1, ultimo + 1):
        f = date(anio, mes, n)
        tipo, factor, motivo = ds.tipo_de_dia(f)
        fila = {"fecha": f, "tipo_dia": tipo, "motivo": motivo, "sedes": {}}
        for s in ds.SEDES:
            fila["sedes"][s] = por_dia.get((f, s))
        filas.append(fila)

    totales = {}
    for s in ds.SEDES:
        cargados = [d for d in dias_db if d.sede == s]
        esperados_fecha = sum(float(d.recursos_esperados) for d in cargados)
        cumplidos = sum(min(d.recursos_trabajaron, float(d.recursos_esperados)) for d in cargados)
        trabajaron = sum(d.recursos_trabajaron for d in cargados)
        factor_mes = ds.factor_total_mes(anio, mes)
        cierre = round(contratados.get(s, 0) * factor_mes, 2)
        pendientes = [f["fecha"] for f in filas if f["sedes"][s] is None and f["fecha"] < hoy]
        totales[s] = {
            "contratados": contratados.get(s, 0),
            "dias_cargados": len(cargados),
            "esperados_a_la_fecha": round(esperados_fecha, 2),
            "trabajaron": trabajaron,
            "cumplidos": round(cumplidos, 2),
            "disponibilidad": round(cumplidos / esperados_fecha * 100, 2) if esperados_fecha else None,
            "esperados_cierre_mes": cierre,
            "dias_sin_cargar": pendientes,
            "alertas": sum(d.total_alertas for d in cargados),
        }

    esp = sum(t["esperados_a_la_fecha"] for t in totales.values())
    cum = sum(t["cumplidos"] for t in totales.values())
    general = {
        "disponibilidad": round(cum / esp * 100, 2) if esp else None,
        "esperados_a_la_fecha": round(esp, 2),
        "cumplidos": round(cum, 2),
        "esperados_cierre_mes": round(sum(t["esperados_cierre_mes"] for t in totales.values()), 2),
        "alertas": sum(t["alertas"] for t in totales.values()),
        "factor_mes": ds.factor_total_mes(anio, mes),
    }
    return filas, totales, general


# ── DASHBOARD ────────────────────────────────────────────────────────────────

@disp_bp.route("/")
@login_required
def dashboard():
    _require("disponibilidad.ver")
    anio, mes = _mes_con_datos()
    filas, totales, general = resumen_mes(anio, mes)
    return render_template(
        "disponibilidad/dashboard.html",
        filas=filas, totales=totales, general=general,
        mes_str=f"{anio}-{mes:02d}", sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE,
        sin_config=not all(totales[s]["contratados"] for s in ds.SEDES),
    )


# ── ACTIVIDADES POR RECURSO (matriz recurso × día) ───────────────────────────

def _codigo_vista(cod):
    """BOLV406 → BOLV-406 (como viene en los exportes)."""
    m = re.fullmatch(r"([A-Z]+)(\d+)([A-Z]*)", cod or "")
    return f"{m.group(1)}-{m.group(2)}{m.group(3)}" if m else (cod or "")


def _completar_detalle(dias):
    """Días guardados antes de existir 'registradas' / 'min_terreno': los recalcula desde
    las filas originales de su carga (sin tocar la disponibilidad) y los deja guardados."""
    faltan = [d for d in dias if d.carga_id and any(
        "min_terreno" not in r or "registradas" not in r for r in json.loads(d.detalle_json or "[]"))]
    if not faltan:
        return
    alias, contratados, cache = _alias(), _contratados(), {}
    for d in faltan:
        if d.carga_id not in cache:
            carga = db.session.get(DispCarga, d.carga_id)
            try:
                cache[d.carga_id] = ds.construir(carga.datos, carga.correcciones, alias, contratados,
                                                 carga.tipo_dia) if carga else None
            except Exception:
                cache[d.carga_id] = None
        r = cache[d.carga_id]
        if not r:
            continue
        nuevos = {x["recurso"]: x for x in r["sedes"][d.sede]["detalle"]}
        detalle = json.loads(d.detalle_json or "[]")
        for x in detalle:
            n = nuevos.get(x.get("recurso"))
            if n:
                for k in ("registradas", "min_terreno", "tiempos"):
                    x[k] = n.get(k, x.get(k))
        d.detalle_json = json.dumps(detalle, ensure_ascii=False)
    db.session.commit()


def hhmm(minutos):
    """132 → '2:12'."""
    m = int(minutos or 0)
    return f"{m // 60}:{m % 60:02d}"


def matriz_actividades(anio: int, mes: int, sede: str = "", modo: str = "validas"):
    """Por recurso: actividades de cada día del mes, total y días trabajados.
    modo = validas (las que cuentan para el indicador) | todas (todas las filas del exporte)
         | tiempo (minutos en terreno: Σ Finalización − Inicio de las actividades válidas)."""
    ultimo = monthrange(anio, mes)[1]
    q = DispDia.query.filter(DispDia.fecha >= date(anio, mes, 1), DispDia.fecha <= date(anio, mes, ultimo))
    if sede:
        q = q.filter(DispDia.sede == sede)
    dias_bd = q.all()
    _completar_detalle(dias_bd)
    filas, cargados, sin_registradas = {}, set(), set()
    for d in dias_bd:
        cargados.add(d.fecha.day)
        try:
            detalle = json.loads(d.detalle_json or "[]")
        except ValueError:
            detalle = []
        for r in detalle:
            cod = r.get("recurso") or ""
            if not cod:
                continue
            f = filas.setdefault((cod, d.sede), {"recurso": cod, "vista": _codigo_vista(cod), "sede": d.sede,
                                                 "dias": {}, "total": 0, "trabajados": 0, "plan": 0,
                                                 "actividades": 0})
            act = int(r.get("actividades") or 0)
            f["actividades"] += act
            if modo == "tiempo":
                if "min_terreno" in r:
                    act = int(r.get("min_terreno") or 0)
                else:
                    sin_registradas.add(d.fecha.day)
                    act = int(round(float(r.get("horas") or 0) * 60))
            elif modo == "todas":
                if "registradas" in r:
                    act = int(r.get("registradas") or 0)
                else:
                    sin_registradas.add(d.fecha.day)   # día cargado antes de guardar este dato
            # estado: ok | sin_actividad (en plan, no trabajó) | no_en_plan (trabajó sin estar en plan)
            f["dias"][d.fecha.day] = {"n": act, "estado": r.get("estado", ""),
                                      "act": int(r.get("actividades") or 0), "tiempos": r.get("tiempos") or []}
            f["total"] += act
            f["trabajados"] += 1 if act > 0 else 0
            f["plan"] += 1 if r.get("en_plan") else 0
    lista = sorted(filas.values(), key=lambda x: (-x["total"], x["recurso"]))
    por_dia = {n: sum(f["dias"].get(n, {}).get("n", 0) for f in lista) for n in range(1, ultimo + 1)}
    return lista, por_dia, sorted(cargados), ultimo, sorted(sin_registradas)


@disp_bp.route("/actividades")
@login_required
def actividades():
    _require("disponibilidad.ver")
    anio, mes = _mes_con_datos()
    sede = request.args.get("sede", "")
    sede = sede if sede in ds.SEDES else ""
    modo = _modo_actividades()
    lista, por_dia, cargados, ultimo, sin_reg = matriz_actividades(anio, mes, sede, modo)
    dias = [{"n": n, "fecha": date(anio, mes, n), "medio": ds.tipo_de_dia(date(anio, mes, n))[0] == "medio",
             "cargado": n in cargados} for n in range(1, ultimo + 1)]
    return render_template("disponibilidad/actividades.html", lista=lista, por_dia=por_dia, dias=dias,
                           total=sum(por_dia.values()), mes_str=f"{anio}-{mes:02d}", sede=sede,
                           sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE, modo=modo, sin_reg=sin_reg,
                           total_act=sum(f["actividades"] for f in lista), hhmm=hhmm)


def _modo_actividades():
    m = request.args.get("modo")
    return m if m in ("todas", "tiempo") else "validas"


@disp_bp.route("/actividades/exportar")
@login_required
def exportar_actividades():
    _require("disponibilidad.ver")
    anio, mes = _mes_param()
    sede = request.args.get("sede", "")
    sede = sede if sede in ds.SEDES else ""
    modo = _modo_actividades()
    lista, por_dia, _, ultimo, _ = matriz_actividades(anio, mes, sede, modo)
    tiempo = modo == "tiempo"
    fmt = (lambda v: hhmm(v) if v else None) if tiempo else (lambda v: v or None)
    filas = []
    for f in lista:
        fila = {"Recurso": f["vista"], "Sede": NOMBRE_SEDE.get(f["sede"], f["sede"])}
        for n in range(1, ultimo + 1):
            fila[n] = fmt(f["dias"].get(n, {}).get("n"))
        fila["Total"] = hhmm(f["total"]) if tiempo else f["total"]
        fila["Días trabajados"] = f["trabajados"]
        if tiempo:
            fila["Horas (decimal)"] = round(f["total"] / 60, 2)
            fila["Actividades válidas"] = f["actividades"]
            fila["Promedio por actividad"] = hhmm(f["total"] / f["actividades"]) if f["actividades"] else None
        filas.append(fila)
    tot = {"Recurso": "TOTAL", "Sede": ""}
    tot.update({n: fmt(por_dia[n]) for n in range(1, ultimo + 1)})
    tot["Total"] = hhmm(sum(por_dia.values())) if tiempo else sum(por_dia.values())
    filas.append(tot)
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(filas).to_excel(xw, index=False, sheet_name="Tiempo en terreno" if tiempo else "Actividades")
        if tiempo:   # detalle de cada actividad: Inicio, Finalización y la resta
            det = [{"Fecha": date(anio, mes, n), "Recurso": f["vista"], "Sede": NOMBRE_SEDE.get(f["sede"], f["sede"]),
                    "Inicio": t[0], "Finalización": t[1], "Duración (h:mm)": hhmm(t[2]), "Minutos": t[2]}
                   for f in lista for n, c in sorted(f["dias"].items()) for t in c.get("tiempos", [])]
            det.sort(key=lambda x: (x["Fecha"], x["Sede"], x["Recurso"], x["Inicio"]))
            pd.DataFrame(det or [{"Fecha": "Sin datos"}]).to_excel(xw, index=False, sheet_name="Detalle actividades")
    buf.seek(0)
    nombre = (f"{'Tiempo_terreno' if tiempo else 'Actividades_' + modo}_{anio}-{mes:02d}"
              f"{'_' + NOMBRE_SEDE[sede] if sede else ''}.xlsx")
    return send_file(buf, as_attachment=True, download_name=nombre,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ── CARGA DE ARCHIVOS ────────────────────────────────────────────────────────

@disp_bp.route("/cargar", methods=["GET", "POST"])
@login_required
def cargar():
    """Sube los 3 archivos, los lee y abre la pantalla de validación (aún no guarda el día)."""
    _require("disponibilidad.cargar")
    if request.method == "GET":
        return render_template("disponibilidad/cargar.html", contratados=_contratados(),
                               sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE)

    try:
        carga, avisos = _crear_borrador(_archivos_de_request(), request.form.get("tipo_dia", "auto"))
    except ErrorCarga as e:
        flash(str(e), "danger")
        return redirect(url_for("disponibilidad.cargar"))
    for a in avisos:
        flash(a, "warning")
    db.session.commit()
    return redirect(url_for("disponibilidad.validar", carga_id=carga.id))


ETIQUETAS = {"CHAPARRAL": "Chaparral", "ESPINAL": "Espinal", "NEO": "Plan Diario NEO"}


class ErrorCarga(Exception):
    """Problema con los archivos de un día; el mensaje se muestra tal cual."""


def _archivos_de_request():
    return {"CHAPARRAL": request.files.get("archivo_chaparral"),
            "ESPINAL": request.files.get("archivo_espinal"),
            "NEO": request.files.get("archivo_neo")}


def _crear_borrador(archivos, tipo_dia="auto"):
    """Lee y valida los 3 archivos de un día y crea la carga en borrador (sin commit).
    Devuelve (carga, avisos). Lanza ErrorCarga si algo no cuadra."""
    for clave, f in archivos.items():
        if not f or not f.filename:
            raise ErrorCarga(f"Falta subir el archivo de {ETIQUETAS[clave]}.")
        if not f.filename.lower().endswith(EXTENSIONES):
            raise ErrorCarga(f"El archivo de {ETIQUETAS[clave]} debe ser Excel (.xlsx).")

    # 1. Exportes de las sedes
    exportes, fechas = {}, {}
    for s in ds.SEDES:
        try:
            fechas[s], exportes[s] = ds.leer_exporte_sede(io.BytesIO(archivos[s].read()))
        except ds.ArchivoInvalido as e:
            raise ErrorCarga(f"Archivo de {ETIQUETAS[s]}: {e}.")

    if len(set(fechas.values())) > 1:
        detalle = ", ".join(f"{ETIQUETAS[s]} {f.strftime('%d/%m/%Y')}" for s, f in fechas.items())
        raise ErrorCarga(f"Los exportes son de fechas distintas ({detalle}). Deben ser del mismo día.")
    fecha = fechas[ds.SEDES[0]]

    # 2. Plan NEO de esa fecha
    try:
        filas_plan = ds.leer_plan_neo(io.BytesIO(archivos["NEO"].read()), fecha)
    except ds.ArchivoInvalido as e:
        raise ErrorCarga(f"Plan Diario NEO: {e}.")

    # 3. ¿Se subió un archivo en el botón equivocado?
    plan_auto = ds.plan_por_sede_auto(filas_plan)
    for s in ds.SEDES:
        otra = ds.detectar_sede_cruzada(s, exportes[s], plan_auto)
        if otra:
            raise ErrorCarga(f"El archivo subido como {ETIQUETAS[s]} parece ser de {ETIQUETAS[otra]} "
                             f"(sus recursos coinciden con el plan de {ETIQUETAS[otra]}). Revisa los archivos.")

    # 4. Recursos contratados (si una sede no está configurada se toma el Plan NEO)
    avisos = []
    for s in ds.SEDES:
        if not DispSede.query.filter_by(sede=s).first():
            db.session.add(DispSede(sede=s, recursos_contratados=len(plan_auto[s]),
                                    actualizado_por=current_user.nombre_completo))
            db.session.flush()
            avisos.append(f"{ETIQUETAS[s]} no tenía recursos contratados configurados; se tomaron "
                          f"{len(plan_auto[s])} recursos {ds.PREFIJO_INDICADOR} del Plan NEO. "
                          f"Ajústalos en Configuración si no es correcto.")

    # 5. Borrador de la carga (los borradores sin confirmar de más de 7 días se limpian)
    DispCarga.query.filter(DispCarga.estado == "borrador",
                           DispCarga.creado_en < datetime.now() - timedelta(days=7)).delete()
    carga = DispCarga(
        fecha=fecha, estado="borrador", tipo_dia=_tipo_valido(tipo_dia),
        datos_json=json.dumps({"fecha": fecha.isoformat(), "exportes": exportes, "plan": filas_plan},
                              ensure_ascii=False),
        archivos_json=json.dumps({k: f.filename[:255] for k, f in archivos.items()}, ensure_ascii=False),
        creado_por=current_user.nombre_completo,
    )
    db.session.add(carga)
    db.session.flush()
    return carga, avisos


# ── VALIDACIÓN EN VIVO ───────────────────────────────────────────────────────

def _alias():
    return {a.origen: a.codigo for a in DispAlias.query.all()}


def _correcciones_de(payload) -> dict:
    """Limpia las correcciones que llegan del navegador."""
    limpias = {}
    for key, val in (payload or {}).items():
        if not isinstance(val, dict) or "|" not in key:
            continue
        codigo = ds.normalizar_recurso(val.get("codigo")) if val.get("codigo") else None
        excluir = bool(val.get("excluir"))
        if codigo or excluir:
            limpias[key[:300]] = {"codigo": codigo, "excluir": excluir}
    return limpias


def _tipo_valido(tipo):
    return tipo if tipo in ("auto", "completo", "medio") else "auto"


def _resultado_json(r):
    """Versión liviana del cálculo para la pantalla (sin el detalle por recurso)."""
    sedes = {}
    for s, v in r["sedes"].items():
        sedes[s] = {k: v[k] for k in ("tipo_dia", "motivo_dia", "factor", "recursos_contratados",
                                       "recursos_esperados", "recursos_plan_neo",
                                       "recursos_trabajaron", "disponibilidad", "alertas")}
        sedes[s]["resumen"] = v["resumen"]
    return {"fecha": r["fecha"], "sedes": sedes, "catalogo": r["catalogo"],
            "total_problemas": r["total_problemas"]}


def _get_carga(carga_id):
    carga = db.session.get(DispCarga, carga_id)
    if not carga:
        abort(404)
    return carga


@disp_bp.route("/validar/<int:carga_id>")
@login_required
def validar(carga_id):
    _require("disponibilidad.cargar")
    carga = _get_carga(carga_id)
    r = ds.construir(carga.datos, carga.correcciones, _alias(), _contratados(),
                     _tipo_valido(carga.tipo_dia))
    return render_template(
        "disponibilidad/validar.html", carga=carga, fecha=carga.fecha,
        resultado=_resultado_json(r), correcciones=carga.correcciones,
        sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE, archivos=carga.archivos,
    )


@disp_bp.route("/validar/<int:carga_id>/calcular", methods=["POST"])
@login_required
def validar_calcular(carga_id):
    """Recalcula con las correcciones de la pantalla (se llama en cada cambio) y las guarda."""
    _require("disponibilidad.cargar")
    carga = _get_carga(carga_id)
    body = request.get_json(silent=True) or {}
    correcciones = _correcciones_de(body.get("correcciones"))
    carga.tipo_dia = _tipo_valido(body.get("tipo_dia"))
    carga.correcciones_json = json.dumps(correcciones, ensure_ascii=False)
    db.session.commit()
    r = ds.construir(carga.datos, correcciones, _alias(), _contratados(), carga.tipo_dia)
    return jsonify(_resultado_json(r))


@disp_bp.route("/validar/<int:carga_id>/confirmar", methods=["POST"])
@login_required
def validar_confirmar(carga_id):
    """Guarda el día con las correcciones y, si se pidió, recuerda las correcciones."""
    _require("disponibilidad.cargar")
    carga = _get_carga(carga_id)
    body = request.get_json(silent=True) or {}
    correcciones = _correcciones_de(body.get("correcciones"))
    carga.tipo_dia = _tipo_valido(body.get("tipo_dia"))
    reemplazo, recordadas, _ = _confirmar(carga, correcciones, body.get("recordar", True))
    db.session.commit()

    fecha = carga.fecha
    msg = ("Se reemplazó" if reemplazo else "Se guardó") + \
          f" la disponibilidad del {fecha.strftime('%d/%m/%Y')}."
    if recordadas:
        msg += f" Se recordarán {recordadas} corrección(es) de código para las próximas cargas."
    flash(msg, "success")
    return jsonify({"ok": True, "url": url_for("disponibilidad.dia", fecha=fecha.isoformat())})


def _confirmar(carga, correcciones, recordar=True):
    """Calcula y guarda el día de la carga (sin commit). Devuelve (reemplazo, recordadas, resultado)."""
    carga.correcciones_json = json.dumps(correcciones, ensure_ascii=False)
    alias = _alias()
    r = ds.construir(carga.datos, correcciones, alias, _contratados(), carga.tipo_dia)

    # Recordar correcciones manuales de código para las próximas cargas
    recordadas = 0
    if recordar:
        for item in r["catalogo"]:
            if item["origen"] != "manual":
                continue
            origen = ds._clave(item["original"])[:120]
            reg = DispAlias.query.filter_by(origen=origen).first() or DispAlias(origen=origen)
            reg.codigo = item["codigo"]
            reg.ejemplo = item["original"][:255]
            reg.creado_por = current_user.nombre_completo
            db.session.add(reg)
            recordadas += 1

    archivos = carga.archivos
    fecha = carga.fecha
    reemplazo = False
    for s in ds.SEDES:
        res = r["sedes"][s]
        dia = DispDia.query.filter_by(fecha=fecha, sede=s).first()
        if dia:
            reemplazo = True
        else:
            dia = DispDia(fecha=fecha, sede=s)
            db.session.add(dia)
        dia.tipo_dia = res["tipo_dia"]
        dia.motivo_dia = res["motivo_dia"]
        dia.factor = res["factor"]
        dia.recursos_contratados = res["recursos_contratados"]
        dia.recursos_esperados = res["recursos_esperados"]
        dia.recursos_plan_neo = res["recursos_plan_neo"]
        dia.recursos_trabajaron = res["recursos_trabajaron"]
        dia.disponibilidad = res["disponibilidad"]
        dia.total_alertas = len(res["alertas"])
        dia.detalle_json = json.dumps(res["detalle"], ensure_ascii=False)
        dia.alertas_json = json.dumps(res["alertas"], ensure_ascii=False)
        dia.resumen_json = json.dumps(res["resumen"], ensure_ascii=False)
        dia.archivo_sede = archivos.get(s)
        dia.archivo_neo = archivos.get("NEO")
        dia.carga_id = carga.id
        dia.cargado_por = current_user.nombre_completo

    # Una sola carga confirmada por fecha: las anteriores dejan de ser la vigente
    DispCarga.query.filter(DispCarga.fecha == fecha, DispCarga.id != carga.id,
                           DispCarga.estado == "confirmada").update({"estado": "reemplazada"})
    carga.estado = "confirmada"
    return reemplazo, recordadas, r


# ── CARGA MASIVA ─────────────────────────────────────────────────────────────

@disp_bp.route("/carga-masiva")
@login_required
def carga_masiva():
    """Pantalla para subir varios días a la vez; el navegador envía un día por petición."""
    _require("disponibilidad.cargar")
    contratados = _contratados()
    return render_template("disponibilidad/carga_masiva.html", sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE,
                           contratados=contratados, sin_config=not all(contratados.get(s) for s in ds.SEDES))


@disp_bp.route("/carga-masiva/dia", methods=["POST"])
@login_required
def carga_masiva_dia():
    """Procesa y guarda directamente un día (sin pantalla de validación).
    Usa las correcciones de código ya guardadas; los días existentes solo se reemplazan si se pide."""
    _require("disponibilidad.cargar")
    if not all(_contratados().get(s) for s in ds.SEDES):
        return jsonify({"ok": False, "error": "Primero configura los recursos contratados de cada sede."})
    try:
        carga, avisos = _crear_borrador(_archivos_de_request(), request.form.get("tipo_dia", "auto"))
    except ErrorCarga as e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(e)})
    if DispDia.query.filter_by(fecha=carga.fecha).first() and request.form.get("reemplazar") != "1":
        db.session.rollback()
        return jsonify({"ok": False, "omitido": True, "fecha": carga.fecha.isoformat(),
                        "error": "Ya estaba cargado (no se reemplazó)."})
    reemplazo, _, r = _confirmar(carga, {}, recordar=False)
    db.session.commit()
    return jsonify({
        "ok": True, "fecha": carga.fecha.isoformat(), "reemplazo": reemplazo, "avisos": avisos,
        "problemas": r["total_problemas"],
        "url": url_for("disponibilidad.dia", fecha=carga.fecha.isoformat()),
        "validar": url_for("disponibilidad.validar", carga_id=carga.id),
        "sedes": {s: {"disponibilidad": v["disponibilidad"], "plan": v["recursos_plan_neo"],
                      "trabajaron": v["recursos_trabajaron"], "alertas": len(v["alertas"]),
                      "tipo_dia": v["tipo_dia"]} for s, v in r["sedes"].items()},
    })


# ── DETALLE DE UN DÍA ────────────────────────────────────────────────────────

@disp_bp.route("/dia/<fecha>")
@login_required
def dia(fecha):
    _require("disponibilidad.ver")
    try:
        f = date.fromisoformat(fecha)
    except ValueError:
        abort(404)
    registros = {d.sede: d for d in DispDia.query.filter_by(fecha=f).all()}
    if not registros:
        flash(f"No hay datos cargados para el {f.strftime('%d/%m/%Y')}.", "warning")
        return redirect(url_for("disponibilidad.dashboard", mes=f.strftime("%Y-%m")))
    _completar_detalle(list(registros.values()))
    return render_template("disponibilidad/dia.html", fecha=f, registros=registros,
                           sedes=[s for s in ds.SEDES if s in registros], nombre_sede=NOMBRE_SEDE, hhmm=hhmm)


@disp_bp.route("/dia/<fecha>/eliminar", methods=["POST"])
@login_required
def eliminar_dia(fecha):
    _require("disponibilidad.cargar")
    try:
        f = date.fromisoformat(fecha)
    except ValueError:
        abort(404)
    DispDia.query.filter_by(fecha=f).delete()
    db.session.commit()
    flash(f"Se eliminó la carga del {f.strftime('%d/%m/%Y')}.", "success")
    return redirect(url_for("disponibilidad.dashboard", mes=f.strftime("%Y-%m")))


# ── CONFIGURACIÓN ────────────────────────────────────────────────────────────

@disp_bp.route("/configuracion", methods=["GET", "POST"])
@login_required
def configuracion():
    _require("disponibilidad.cargar")
    hoy = date.today()
    if request.method == "POST":
        valores = {}
        for s in ds.SEDES:
            valor = request.form.get(f"contratados_{s}", "").strip()
            if not valor.isdigit():
                flash(f"El valor de {NOMBRE_SEDE[s]} debe ser un número entero.", "danger")
                return redirect(url_for("disponibilidad.configuracion"))
            valores[s] = int(valor)
        desde = None
        if request.form.get("recalcular"):
            try:
                desde = date.fromisoformat(request.form.get("desde", ""))
            except ValueError:
                flash("La fecha desde la cual recalcular no es válida.", "danger")
                return redirect(url_for("disponibilidad.configuracion"))

        for s, v in valores.items():
            reg = DispSede.query.filter_by(sede=s).first() or DispSede(sede=s)
            reg.recursos_contratados = v
            reg.actualizado_por = current_user.nombre_completo
            db.session.add(reg)

        msg = "Recursos contratados actualizados."
        if desde:
            n = recalcular_dias_guardados(valores, desde)
            msg += (f" Se recalcularon {n} registro(s) cargados desde el "
                    f"{desde.strftime('%d/%m/%Y')}.") if n else \
                   f" No había días cargados desde el {desde.strftime('%d/%m/%Y')}."
        else:
            msg += " Los días ya cargados no se modificaron."
        db.session.commit()
        flash(msg, "success")
        return redirect(url_for("disponibilidad.configuracion"))

    return render_template(
        "disponibilidad/configuracion.html",
        registros={s.sede: s for s in DispSede.query.all()},
        sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE,
        festivos=sorted(ds.festivos_colombia(hoy.year).items()), anio=hoy.year,
        alias=DispAlias.query.order_by(DispAlias.codigo).all(),
        desde_default=hoy.replace(day=1).isoformat(),
    )


def recalcular_dias_guardados(contratados: dict, desde: date) -> int:
    """
    Aplica los recursos contratados nuevos a los días ya guardados desde `desde`:
    recalcula esperados, disponibilidad y la alerta Plan NEO vs. contrato.
    El tipo de día (completo/medio) y los recursos que trabajaron no cambian.
    """
    n = 0
    for dia in DispDia.query.filter(DispDia.fecha >= desde).all():
        if dia.sede not in contratados:
            continue
        c = contratados[dia.sede]
        esperados = round(c * float(dia.factor), 2)
        cumplidos = min(dia.recursos_trabajaron, esperados)
        dia.recursos_contratados = c
        dia.recursos_esperados = esperados
        dia.disponibilidad = round(cumplidos / esperados * 100, 2) if esperados else 0
        alertas = [a for a in dia.alertas if a.get("tipo") != "plan_vs_contrato"]
        if dia.recursos_plan_neo != c:
            alertas.append({"tipo": "plan_vs_contrato", "recurso": "",
                            "mensaje": f"El Plan NEO tiene {dia.recursos_plan_neo} recursos y el "
                                       f"contrato {c}."})
        dia.alertas_json = json.dumps(alertas, ensure_ascii=False)
        dia.total_alertas = len(alertas)
        n += 1
    return n


@disp_bp.route("/alias/<int:alias_id>/eliminar", methods=["POST"])
@login_required
def eliminar_alias(alias_id):
    _require("disponibilidad.cargar")
    reg = db.session.get(DispAlias, alias_id)
    if reg:
        db.session.delete(reg)
        db.session.commit()
        flash(f"Se eliminó la corrección guardada para «{reg.ejemplo or reg.origen}».", "success")
    return redirect(url_for("disponibilidad.configuracion"))


# ── EXPORTAR ─────────────────────────────────────────────────────────────────

@disp_bp.route("/exportar")
@login_required
def exportar():
    _require("disponibilidad.ver")
    anio, mes = _mes_param()
    filas, totales, general = resumen_mes(anio, mes)

    diario = []
    for fila in filas:
        for s in ds.SEDES:
            d = fila["sedes"][s]
            diario.append({
                "Fecha": fila["fecha"], "Sede": NOMBRE_SEDE[s],
                "Tipo de día": d.motivo_dia if d else fila["motivo"],
                "Contratados": d.recursos_contratados if d else None,
                "Esperados": float(d.recursos_esperados) if d else None,
                "Plan NEO": d.recursos_plan_neo if d else None,
                "Trabajaron": d.recursos_trabajaron if d else None,
                "Disponibilidad %": float(d.disponibilidad) if d else None,
                "Alertas": d.total_alertas if d else None,
                "Estado": "Cargado" if d else "Sin cargar",
            })
    mensual = [{
        "Sede": NOMBRE_SEDE[s], "Contratados": t["contratados"],
        "Días cargados": t["dias_cargados"], "Esperados a la fecha": t["esperados_a_la_fecha"],
        "Trabajaron": t["trabajaron"], "Disponibilidad %": t["disponibilidad"],
        "Esperados cierre de mes": t["esperados_cierre_mes"], "Alertas": t["alertas"],
    } for s, t in totales.items()]

    recursos, alertas = [], []
    dias_mes = DispDia.query.filter(
            DispDia.fecha >= date(anio, mes, 1),
            DispDia.fecha <= date(anio, mes, monthrange(anio, mes)[1])
    ).order_by(DispDia.fecha, DispDia.sede).all()
    _completar_detalle(dias_mes)
    for d in dias_mes:
        for r in d.detalle:
            recursos.append({"Fecha": d.fecha, "Sede": NOMBRE_SEDE.get(d.sede, d.sede),
                             "Recurso": r["recurso"], "En Plan NEO": "Sí" if r["en_plan"] else "No",
                             "Trabajó": "Sí" if r["trabajo"] else "No",
                             "Actividades válidas": r["actividades"], "Horas": r["horas"],
                             "Tiempo en terreno (h:mm)": hhmm(r["min_terreno"]) if "min_terreno" in r else None,
                             "Inicio": r["inicio"], "Fin": r["fin"]})
        for a in d.alertas:
            alertas.append({"Fecha": d.fecha, "Sede": NOMBRE_SEDE.get(d.sede, d.sede),
                            "Recurso": a["recurso"], "Alerta": a["mensaje"]})

    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(mensual).to_excel(xw, sheet_name="Resumen mes", index=False)
        pd.DataFrame(diario).to_excel(xw, sheet_name="Diario", index=False)
        pd.DataFrame(recursos).to_excel(xw, sheet_name="Recursos", index=False)
        pd.DataFrame(alertas or [{"Alerta": "Sin alertas"}]).to_excel(xw, sheet_name="Alertas", index=False)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"Disponibilidad_{anio}-{mes:02d}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
