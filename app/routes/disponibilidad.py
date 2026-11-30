"""
Módulo Disponibilidad — carga de exportes (Chaparral, Espinal) y Plan Diario NEO,
validación cruzada y cálculo del indicador diario y mensual.
"""
import io
import json
from calendar import monthrange
from datetime import date

import pandas as pd
from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, abort, send_file)
from flask_login import login_required, current_user

from app.extensions import db
from app.models.disponibilidad import DispSede, DispDia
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
    anio, mes = _mes_param()
    filas, totales, general = resumen_mes(anio, mes)
    return render_template(
        "disponibilidad/dashboard.html",
        filas=filas, totales=totales, general=general,
        mes_str=f"{anio}-{mes:02d}", sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE,
        sin_config=not all(totales[s]["contratados"] for s in ds.SEDES),
    )


# ── CARGA DE ARCHIVOS ────────────────────────────────────────────────────────

@disp_bp.route("/cargar", methods=["GET", "POST"])
@login_required
def cargar():
    _require("disponibilidad.cargar")
    if request.method == "GET":
        return render_template("disponibilidad/cargar.html", contratados=_contratados(),
                               sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE)

    archivos = {
        "CHAPARRAL": request.files.get("archivo_chaparral"),
        "ESPINAL": request.files.get("archivo_espinal"),
        "NEO": request.files.get("archivo_neo"),
    }
    etiquetas = {"CHAPARRAL": "Chaparral", "ESPINAL": "Espinal", "NEO": "Plan Diario NEO"}
    for clave, f in archivos.items():
        if not f or not f.filename:
            flash(f"Falta subir el archivo de {etiquetas[clave]}.", "danger")
            return redirect(url_for("disponibilidad.cargar"))
        if not f.filename.lower().endswith(EXTENSIONES):
            flash(f"El archivo de {etiquetas[clave]} debe ser Excel (.xlsx).", "danger")
            return redirect(url_for("disponibilidad.cargar"))

    tipo_forzado = request.form.get("tipo_dia", "auto")

    # 1. Exportes de las sedes
    leidos = {}
    for s in ds.SEDES:
        try:
            leidos[s] = ds.leer_exporte_sede(io.BytesIO(archivos[s].read()))
        except ds.ArchivoInvalido as e:
            flash(f"Archivo de {etiquetas[s]}: {e}.", "danger")
            return redirect(url_for("disponibilidad.cargar"))

    fechas = {s: leidos[s][0] for s in ds.SEDES}
    if len(set(fechas.values())) > 1:
        detalle = ", ".join(f"{etiquetas[s]} {f.strftime('%d/%m/%Y')}" for s, f in fechas.items())
        flash(f"Los exportes son de fechas distintas ({detalle}). Deben ser del mismo día.", "danger")
        return redirect(url_for("disponibilidad.cargar"))
    fecha = fechas[ds.SEDES[0]]

    # 2. Plan NEO de esa fecha
    try:
        plan, info_plan = ds.leer_plan_neo(io.BytesIO(archivos["NEO"].read()), fecha)
    except ds.ArchivoInvalido as e:
        flash(f"Plan Diario NEO: {e}.", "danger")
        return redirect(url_for("disponibilidad.cargar"))

    # 3. ¿Se subió un archivo en el botón equivocado?
    for s in ds.SEDES:
        otra = ds.detectar_sede_cruzada(s, leidos[s][1], plan)
        if otra:
            flash(f"El archivo subido en el botón {etiquetas[s]} parece ser de {etiquetas[otra]} "
                  f"(sus recursos coinciden con el plan de {etiquetas[otra]}). Revisa los archivos.",
                  "danger")
            return redirect(url_for("disponibilidad.cargar"))

    # 4. Recursos contratados (si una sede no está configurada se toma el Plan NEO)
    for s in ds.SEDES:
        if not DispSede.query.filter_by(sede=s).first():
            db.session.add(DispSede(sede=s, recursos_contratados=len(plan[s]),
                                    actualizado_por=current_user.nombre_completo))
            flash(f"{etiquetas[s]} no tenía recursos contratados configurados; se tomaron "
                  f"{len(plan[s])} recursos {ds.PREFIJO_INDICADOR} del Plan NEO. "
                  f"Ajústalos en Configuración si no es correcto.",
                  "warning")
    db.session.flush()
    contratados = _contratados()

    # 5. Calcular y guardar (si la fecha ya existía, se reemplaza)
    reemplazo = False
    for s in ds.SEDES:
        _, recursos, resumen = leidos[s]
        resumen = dict(resumen, omitidos_plan=info_plan[s]["omitidos"],
                       normalizados_plan=info_plan[s]["normalizados"])
        res =ds.calcular_sede(s, fecha, recursos, plan[s], contratados[s], tipo_forzado)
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
        dia.resumen_json = json.dumps(resumen, ensure_ascii=False)
        dia.archivo_sede = archivos[s].filename[:255]
        dia.archivo_neo = archivos["NEO"].filename[:255]
        dia.cargado_por = current_user.nombre_completo
    db.session.commit()

    flash(("Se reemplazó" if reemplazo else "Se calculó") +
          f" la disponibilidad del {fecha.strftime('%d/%m/%Y')}.", "success")
    return redirect(url_for("disponibilidad.dia", fecha=fecha.isoformat()))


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
    return render_template("disponibilidad/dia.html", fecha=f, registros=registros,
                           sedes=[s for s in ds.SEDES if s in registros], nombre_sede=NOMBRE_SEDE)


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
    if request.method == "POST":
        for s in ds.SEDES:
            valor = request.form.get(f"contratados_{s}", "").strip()
            if not valor.isdigit():
                flash(f"El valor de {NOMBRE_SEDE[s]} debe ser un número entero.", "danger")
                return redirect(url_for("disponibilidad.configuracion"))
            reg = DispSede.query.filter_by(sede=s).first() or DispSede(sede=s)
            reg.recursos_contratados = int(valor)
            reg.actualizado_por = current_user.nombre_completo
            db.session.add(reg)
        db.session.commit()
        flash("Recursos contratados actualizados. Aplican a las próximas cargas.", "success")
        return redirect(url_for("disponibilidad.configuracion"))

    hoy = date.today()
    return render_template(
        "disponibilidad/configuracion.html",
        registros={s.sede: s for s in DispSede.query.all()},
        sedes=ds.SEDES, nombre_sede=NOMBRE_SEDE,
        festivos=sorted(ds.festivos_colombia(hoy.year).items()), anio=hoy.year,
    )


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
    for d in DispDia.query.filter(
            DispDia.fecha >= date(anio, mes, 1),
            DispDia.fecha <= date(anio, mes, monthrange(anio, mes)[1])
    ).order_by(DispDia.fecha, DispDia.sede).all():
        for r in d.detalle:
            recursos.append({"Fecha": d.fecha, "Sede": NOMBRE_SEDE.get(d.sede, d.sede),
                             "Recurso": r["recurso"], "En Plan NEO": "Sí" if r["en_plan"] else "No",
                             "Trabajó": "Sí" if r["trabajo"] else "No",
                             "Actividades válidas": r["actividades"], "Horas": r["horas"],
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
