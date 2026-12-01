"""
Parqueadero — registro de lavadas y mecánica, reparto 60/40 con el socio y facturación.
"""
import io
import json
import re
from datetime import date, datetime, timedelta
from itertools import zip_longest

import pandas as pd
from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, abort, send_file, jsonify)
from flask_login import login_required, current_user

from app.extensions import db
from app.models.parq_cliente import ParqCliente
from app.models.parq_servicio import (ParqServicio, ParqServicioMaterial, ParqFactura,
                                      ParqFacturaItem, ParqFacturaConfig, ParqInsumo, ParqInsumoMov,
                                      FACTURA_OPCIONES, leer_opciones_factura)
from app.routes.parqueadero import _cop
from app.services.parq_inventario_service import revertir_consumos, registrar_consumos

parq_serv_bp = Blueprint("parq_servicios", __name__, url_prefix="/parqueadero")

TIPOS = {"lavada": "Lavadas", "mecanica": "Mecánica"}
PERMISO = "parqueadero.servicios"


def _require(permiso):
    if not current_user.tiene_permiso(permiso):
        abort(403)


def _usuario():
    return getattr(current_user, "nombre_completo", None) or getattr(current_user, "username", "")


def _num(valor, defecto=0.0):
    """Convierte '45.000', '$ 45.000', '45000', '45000,5' a número. Vacío → defecto."""
    if valor is None:
        return defecto
    if isinstance(valor, (int, float)):
        return float(valor)
    s = re.sub(r"[^\d,.]", "", str(valor))
    if not s:
        return defecto
    if re.fullmatch(r"\d{1,3}([.,]\d{3})+", s):
        return float(re.sub(r"[.,]", "", s))
    m = re.fullmatch(r"(\d{1,3}(?:\.\d{3})+|\d+),(\d{1,2})", s)
    if m:
        return float(m.group(1).replace(".", "") + "." + m.group(2))
    try:
        return float(s)
    except ValueError:
        return defecto


def _placa(valor):
    return re.sub(r"[^A-Z0-9]", "", str(valor or "").upper())[:20]


def _mes_param():
    hoy = date.today()
    txt = request.args.get("mes", f"{hoy.year}-{hoy.month:02d}")
    try:
        anio, mes = int(txt[:4]), int(txt[5:7])
        date(anio, mes, 1)
    except (ValueError, IndexError):
        anio, mes = hoy.year, hoy.month
    return anio, mes


def _rango_mes(anio, mes):
    ini = date(anio, mes, 1)
    fin = date(anio + (mes == 12), mes % 12 + 1, 1)
    return ini, fin


MESES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
         "septiembre", "octubre", "noviembre", "diciembre"]


def _fecha(txt):
    try:
        return date.fromisoformat((txt or "").strip()[:10])
    except ValueError:
        return None


def _fin_mes(d):
    return _rango_mes(d.year, d.month)[1] - timedelta(days=1)


def _primer_servicio():
    return db.session.query(db.func.min(ParqServicio.fecha))\
        .filter(ParqServicio.eliminado == False).scalar()  # noqa: E712


def _rango_param():
    """
    Periodo a consultar: ?desde=AAAA-MM-DD&hasta=AAAA-MM-DD (cualquier rango, varios meses),
    o ?mes=AAAA-MM (compatibilidad). Sin nada → mes actual.
    """
    hoy = date.today()
    ini, fin = _fecha(request.args.get("desde")), _fecha(request.args.get("hasta"))
    if not ini and not fin and request.args.get("mes"):
        anio, mes = _mes_param()
        ini = date(anio, mes, 1)
        fin = _fin_mes(ini)
    if not ini and not fin:
        ini, fin = hoy.replace(day=1), _fin_mes(hoy)
    primero = _primer_servicio()
    if not ini:
        ini = min(primero or fin, fin)
    if not fin:
        fin = max(hoy, ini)
    if ini > fin:
        ini, fin = fin, ini

    if ini.day == 1 and fin == _fin_mes(ini):
        etiqueta = f"{MESES[ini.month - 1]} {ini.year}"
    elif ini.day == 1 and fin == _fin_mes(fin):
        etiqueta = f"{MESES[ini.month - 1]} {ini.year} a {MESES[fin.month - 1]} {fin.year}"
    else:
        etiqueta = f"{ini.strftime('%d/%m/%Y')} a {fin.strftime('%d/%m/%Y')}"

    ant = (hoy.replace(day=1) - timedelta(days=1)).replace(day=1)
    tres = hoy.replace(day=1)
    for _ in range(2):
        tres = (tres - timedelta(days=1)).replace(day=1)
    presets = []
    for label, a, b in (("Este mes", hoy.replace(day=1), _fin_mes(hoy)),
                        ("Mes anterior", ant, _fin_mes(ant)),
                        ("Últimos 3 meses", tres, _fin_mes(hoy)),
                        ("Este año", date(hoy.year, 1, 1), date(hoy.year, 12, 31)),
                        ("Todo", (primero or hoy).replace(day=1), _fin_mes(hoy))):
        presets.append({"label": label, "desde": a.isoformat(), "hasta": b.isoformat(),
                        "activo": a == ini and b == fin})
    return {"ini": ini, "fin": fin, "desde": ini.isoformat(), "hasta": fin.isoformat(),
            "etiqueta": etiqueta, "presets": presets}


def resumen_servicios(lista):
    """Totales de una lista de servicios para los KPIs y el Excel."""
    r = {"cantidad": len(lista), "mano_obra": 0.0, "materiales": 0.0, "total": 0.0,
         "propio": 0.0, "socio": 0.0, "cobrado": 0.0, "pendiente": 0.0, "pendiente_n": 0,
         "socio_cobrado": 0.0, "lavadas": 0, "mecanica": 0, "costo_materiales": 0.0,
         "ganancia": 0.0, "propio_mano_obra": 0.0, "sin_facturar": 0.0, "sin_facturar_n": 0,
         "materiales_sin_costo": 0.0}
    for s in lista:
        r["mano_obra"] += float(s.valor_mano_obra or 0)
        r["materiales"] += float(s.valor_materiales or 0)
        r["total"] += s.total
        r["propio"] += s.ingreso_propio
        r["propio_mano_obra"] += s.parte_propia_mano_obra
        r["socio"] += s.parte_socio
        r["costo_materiales"] += s.costo_materiales
        r["materiales_sin_costo"] += float(s.valor_materiales or 0) - s.venta_materiales_con_costo
        r["ganancia"] += s.ganancia_propia
        if s.pagado:
            r["cobrado"] += s.total
            r["socio_cobrado"] += s.parte_socio
        else:
            r["pendiente"] += s.total
            r["pendiente_n"] += 1
        if not s.factura_id:
            r["sin_facturar"] += s.total
            r["sin_facturar_n"] += 1
        r["lavadas" if s.tipo == "lavada" else "mecanica"] += 1
    r["utilidad_materiales"] = r["materiales"] - r["costo_materiales"]
    r["consumibles"] = 0.0
    r["ganancia_neta"] = r["ganancia"]
    return r


def _servicios_rango(ini, fin, tipo=""):
    q = ParqServicio.query.filter(ParqServicio.eliminado == False,  # noqa: E712
                                  ParqServicio.fecha >= ini, ParqServicio.fecha <= fin)
    if tipo in TIPOS:
        q = q.filter(ParqServicio.tipo == tipo)
    return q


def compras_consumibles(ini, fin):
    """Compras de insumos de consumo libre (no descontables) en el rango, por área y por mes.
    Son gasto del periodo porque no se descuentan servicio a servicio."""
    filas = db.session.query(ParqInsumoMov.fecha, ParqInsumoMov.valor_total, ParqInsumo.area)\
        .join(ParqInsumo, ParqInsumo.id == ParqInsumoMov.insumo_id)\
        .filter(ParqInsumoMov.tipo == "compra", ParqInsumo.descontable == False,  # noqa: E712
                ParqInsumoMov.fecha >= ini, ParqInsumoMov.fecha <= fin).all()
    por_area, por_mes = {"lavada": 0.0, "mecanica": 0.0, "general": 0.0}, {}
    for fecha, valor, area in filas:
        area = area if area in por_area else "general"
        v = float(valor or 0)
        por_area[area] += v
        por_mes.setdefault((fecha.year, fecha.month), {"lavada": 0.0, "mecanica": 0.0, "general": 0.0})
        por_mes[(fecha.year, fecha.month)][area] += v
    return por_area, por_mes


def panorama(ini, fin):
    """Comparativo lavadas vs mecánica y desglose mensual del rango."""
    lista = _servicios_rango(ini, fin).order_by(ParqServicio.fecha, ParqServicio.id).all()
    por_tipo = {t: resumen_servicios([s for s in lista if s.tipo == t]) for t in TIPOS}
    total = resumen_servicios(lista)
    cons_area, cons_mes = compras_consumibles(ini, fin)
    por_tipo["lavada"]["consumibles"] = cons_area["lavada"]
    por_tipo["mecanica"]["consumibles"] = cons_area["mecanica"]
    total["consumibles"] = sum(cons_area.values())
    total["consumibles_general"] = cons_area["general"]
    for r in list(por_tipo.values()) + [total]:
        r["ganancia_neta"] = r["ganancia"] - r["consumibles"]

    meses = []
    cur = ini.replace(day=1)
    while cur <= fin:
        a, b = max(cur, ini), min(_fin_mes(cur), fin)
        del_mes = [s for s in lista if a <= s.fecha <= b]
        fila = {"label": f"{MESES[cur.month - 1].capitalize()} {cur.year}", "desde": a, "hasta": b,
                "total": resumen_servicios(del_mes),
                "tipos": {t: resumen_servicios([s for s in del_mes if s.tipo == t]) for t in TIPOS}}
        fila["consumibles"] = sum(cons_mes.get((cur.year, cur.month), {}).values())
        fila["ganancia_neta"] = fila["total"]["ganancia"] - fila["consumibles"]
        meses.append(fila)
        cur = _rango_mes(cur.year, cur.month)[1]
    return {"lista": lista, "por_tipo": por_tipo, "total": total, "meses": meses}


# ── LISTADO ──────────────────────────────────────────────────────────────────

@parq_serv_bp.route("/servicios")
@login_required
def servicios():
    _require(PERMISO)
    rango = _rango_param()
    tipo = request.args.get("tipo", "")
    estado = request.args.get("estado", "")
    q = _placa(request.args.get("q", ""))

    query = _servicios_rango(rango["ini"], rango["fin"], tipo)
    if estado == "pagado":
        query = query.filter(ParqServicio.pagado == True)  # noqa: E712
    elif estado == "pendiente":
        query = query.filter(ParqServicio.pagado == False)  # noqa: E712
    elif estado == "sin_factura":
        query = query.filter(ParqServicio.factura_id.is_(None))
    if q:
        query = query.filter(ParqServicio.placa.contains(q))
    lista = query.order_by(ParqServicio.fecha.desc(), ParqServicio.id.desc()).all()

    cfg = ParqFacturaConfig.obtener()
    return render_template(
        "parqueadero/servicios.html", lista=lista, res=resumen_servicios(lista),
        rango=rango, tipo=tipo, estado=estado, q=q, tipos=TIPOS,
        cfg=cfg, cop=_cop, hoy=date.today(), nav_tipo=tipo,
    )


@parq_serv_bp.route("/servicios/panorama")
@login_required
def panorama_servicios():
    _require(PERMISO)
    rango = _rango_param()
    data = panorama(rango["ini"], rango["fin"])
    return render_template("parqueadero/panorama.html", rango=rango, p=data, tipos=TIPOS,
                           cfg=ParqFacturaConfig.obtener(), cop=_cop, nav_tipo="panorama")


# ── CREAR / EDITAR ───────────────────────────────────────────────────────────

def _guardar_desde_form(s: ParqServicio):
    """Llena el servicio con los datos del formulario y mueve el inventario.
    Devuelve (error, avisos_de_stock)."""
    f = request.form
    tipo = f.get("tipo", s.tipo)
    if tipo not in TIPOS:
        return "Tipo de servicio no válido.", []
    placa = _placa(f.get("placa"))
    if not placa:
        return "La placa es obligatoria.", []
    try:
        fecha = date.fromisoformat(f.get("fecha", ""))
    except ValueError:
        return "La fecha no es válida.", []
    mano_obra = _num(f.get("valor_mano_obra"))
    if mano_obra < 0:
        return "El valor no puede ser negativo.", []

    # Materiales (solo mecánica). Cada renglón puede venir del inventario (mat_insumo).
    materiales = []
    if tipo == "mecanica":
        descs = f.getlist("mat_desc")
        filas = list(zip_longest(descs, f.getlist("mat_cant"), f.getlist("mat_valor"),
                                 f.getlist("mat_insumo"), fillvalue=""))[:len(descs)]
        for d_, c_, v_, i_ in filas:
            d_ = (d_ or "").strip()
            insumo = db.session.get(ParqInsumo, int(i_)) if str(i_).isdigit() else None
            if insumo and not d_:
                d_ = insumo.nombre
            if not d_ and not _num(v_):
                continue
            if not d_:
                return "Cada material debe tener una descripción.", []
            cant = _num(c_, 1.0) or 1.0
            materiales.append((d_[:200], cant, _num(v_), insumo))
    if mano_obra <= 0 and not materiales:
        return "Ingresa el valor del servicio.", []

    km = None
    if tipo == "mecanica" and f.get("kilometraje", "").strip():
        km = int(_num(f.get("kilometraje")))

    cfg = ParqFacturaConfig.obtener()
    cliente = ParqCliente.query.filter_by(placa=placa).first()

    s.tipo = tipo
    s.fecha = fecha
    s.placa = placa
    s.cliente_id = cliente.id if cliente else None
    s.cliente_nombre = (f.get("cliente_nombre") or (cliente.nombre if cliente else "")).strip()[:200] or None
    s.cliente_telefono = (f.get("cliente_telefono") or (cliente.telefono if cliente else "")).strip()[:30] or None
    s.descripcion = (f.get("descripcion") or "").strip()[:300] or None
    s.kilometraje = km
    s.valor_mano_obra = mano_obra
    s.aplica_reparto = bool(f.get("aplica_reparto"))
    if s.id is None or s.pct_propio is None:
        s.pct_propio = cfg.pct_propio
    s.observaciones = (f.get("observaciones") or "").strip() or None

    # Inventario: devolver lo que había consumido antes y volver a descontar lo de ahora.
    # Si el insumo ya estaba en el servicio se conserva el costo con que se usó.
    costos_previos = {m.insumo_id: m.costo_unitario for m in s.materiales if m.insumo_id}
    if s.id:
        revertir_consumos(s.id)
    s.materiales.clear()
    for d_, c_, v_, ins in materiales:
        costo = None
        if ins and ins.descontable:
            costo = costos_previos.get(ins.id)
            if costo is None:
                costo = float(ins.costo_promedio or 0)
        s.materiales.append(ParqServicioMaterial(descripcion=d_, cantidad=c_, valor_unitario=v_,
                                                 insumo=ins, costo_unitario=costo))
    s.valor_materiales = round(sum(c_ * v_ for _, c_, v_, _i in materiales), 2)

    # Pago
    if f.get("pagado"):
        s.pagado = True
        try:
            s.fecha_pago = date.fromisoformat(f.get("fecha_pago") or "")
        except ValueError:
            s.fecha_pago = fecha
        s.medio_pago = f.get("medio_pago") or "efectivo"
        s.entidad_pago = (f.get("entidad_pago") or "").strip()[:50] or None
    else:
        s.pagado, s.fecha_pago, s.medio_pago, s.entidad_pago = False, None, None, None
    if s.id is None:
        db.session.add(s)
    return None, registrar_consumos(s, _usuario())


@parq_serv_bp.route("/servicios/nuevo", methods=["GET", "POST"])
@login_required
def nuevo_servicio():
    _require(PERMISO)
    tipo = request.values.get("tipo", "lavada")
    if tipo not in TIPOS:
        tipo = "lavada"
    s = ParqServicio(tipo=tipo, fecha=date.today(), aplica_reparto=True)
    if request.method == "POST":
        s.registrado_por = _usuario()
        error, avisos = _guardar_desde_form(s)
        if error:
            flash(error, "danger")
        else:
            db.session.commit()
            flash(f"{s.tipo_label} registrada: {s.placa} por {_cop(s.total)}.", "success")
            for a in avisos:
                flash(a, "warning")
            if request.form.get("otro"):
                return redirect(url_for("parq_servicios.nuevo_servicio", tipo=s.tipo))
            return redirect(url_for("parq_servicios.servicios", tipo=s.tipo,
                                    mes=s.fecha.strftime("%Y-%m")))
    return _render_form(s)


@parq_serv_bp.route("/servicios/<int:sid>/editar", methods=["GET", "POST"])
@login_required
def editar_servicio(sid):
    _require(PERMISO)
    s = ParqServicio.query.filter_by(id=sid, eliminado=False).first_or_404()
    if request.method == "POST":
        error, avisos = _guardar_desde_form(s)
        if error:
            flash(error, "danger")
            db.session.rollback()
            s = db.session.get(ParqServicio, sid)
        else:
            db.session.commit()
            flash("Servicio actualizado.", "success")
            for a in avisos:
                flash(a, "warning")
            return redirect(url_for("parq_servicios.servicios", tipo=s.tipo,
                                    mes=s.fecha.strftime("%Y-%m")))
    return _render_form(s)


def _render_form(s):
    cfg = ParqFacturaConfig.obtener()
    clientes = {c.placa: {"nombre": c.nombre, "telefono": c.telefono or ""}
                for c in ParqCliente.query.filter_by(activo=True).all()}
    usados = {m.insumo_id for m in s.materiales if m.insumo_id}
    insumos = ParqInsumo.query.filter(db.or_(db.and_(ParqInsumo.activo == True,  # noqa: E712
                                                     ParqInsumo.area != "lavada"),
                                             ParqInsumo.id.in_(usados or {0})))\
        .order_by(ParqInsumo.nombre).all()
    # Stock disponible para este servicio: lo que hay + lo que él mismo ya había descontado
    propio = {}
    for m in s.materiales:
        if m.insumo_id and m.insumo and m.insumo.descontable:
            propio[m.insumo_id] = propio.get(m.insumo_id, 0) + float(m.cantidad or 0)
    insumos_js = {i.id: {"nombre": i.nombre, "unidad": i.unidad, "descontable": i.descontable,
                         "stock": float(i.stock or 0) + propio.get(i.id, 0),
                         "costo": float(i.costo_promedio or 0), "precio": float(i.precio_venta or 0)}
                  for i in insumos}
    return render_template("parqueadero/servicio_form.html", s=s, cfg=cfg, tipos=TIPOS,
                           clientes=clientes, cop=_cop, hoy=date.today(), nav_tipo=s.tipo,
                           insumos=insumos, insumos_js=insumos_js)


# ── PAGO / ELIMINAR ──────────────────────────────────────────────────────────

@parq_serv_bp.route("/servicios/<int:sid>/pago", methods=["POST"])
@login_required
def marcar_pago(sid):
    _require(PERMISO)
    s = ParqServicio.query.filter_by(id=sid, eliminado=False).first_or_404()
    if request.form.get("accion") == "quitar":
        s.pagado, s.fecha_pago, s.medio_pago, s.entidad_pago = False, None, None, None
        flash(f"{s.placa}: se marcó como pendiente de pago.", "warning")
    else:
        medio = request.form.get("medio_pago") or "efectivo"
        entidad = (request.form.get("entidad_pago") or "").strip() or None
        if medio == "transferencia" and not entidad:
            flash("Para transferencia indica la entidad (Nequi, Daviplata, banco…).", "danger")
            return redirect(request.referrer or url_for("parq_servicios.servicios"))
        s.pagado = True
        try:
            s.fecha_pago = date.fromisoformat(request.form.get("fecha_pago") or "")
        except ValueError:
            s.fecha_pago = date.today()
        s.medio_pago, s.entidad_pago = medio, entidad
        flash(f"{s.placa}: pago registrado por {_cop(s.total)}.", "success")
    db.session.commit()
    return redirect(request.referrer or url_for("parq_servicios.servicios"))


@parq_serv_bp.route("/servicios/<int:sid>/eliminar", methods=["POST"])
@login_required
def eliminar_servicio(sid):
    _require("parqueadero.eliminar")
    s = ParqServicio.query.filter_by(id=sid, eliminado=False).first_or_404()
    if s.factura_id and s.factura and s.factura.estado == "emitida":
        flash(f"No se puede eliminar: está en la factura {s.factura.numero}. Anula la factura primero.",
              "danger")
        return redirect(request.referrer or url_for("parq_servicios.servicios"))
    s.eliminado, s.eliminado_por, s.eliminado_en = True, _usuario(), datetime.now()
    devueltos = revertir_consumos(s.id)
    db.session.commit()
    flash("Servicio eliminado." + (f" Se devolvió al inventario lo que había usado ({len(devueltos)} insumo(s))."
                                   if devueltos else ""), "success")
    return redirect(request.referrer or url_for("parq_servicios.servicios"))


# ── EXPORTAR ─────────────────────────────────────────────────────────────────

@parq_serv_bp.route("/servicios/exportar")
@login_required
def exportar_servicios():
    _require(PERMISO)
    rango = _rango_param()
    pano = panorama(rango["ini"], rango["fin"])
    tipo = request.args.get("tipo", "")
    lista = [s for s in pano["lista"] if tipo not in TIPOS or s.tipo == tipo]
    cfg = ParqFacturaConfig.obtener()
    socio = cfg.nombre_socio or "Socio"
    filas = [{
        "Fecha": s.fecha, "Tipo": s.tipo_label, "Placa": s.placa, "Cliente": s.cliente_nombre,
        "Descripción": s.descripcion, "Kilometraje": s.kilometraje,
        "Mano de obra": float(s.valor_mano_obra or 0), "Materiales": float(s.valor_materiales or 0),
        "Total": s.total, "Reparto": f"{float(s.pct_propio):g}/{100 - float(s.pct_propio):g}" if s.aplica_reparto else "No",
        "Costo materiales": s.costo_materiales,
        "Mi parte": s.ingreso_propio, "Mi ganancia": s.ganancia_propia, f"Parte {socio}": s.parte_socio,
        "Pagado": "Sí" if s.pagado else "No", "Fecha pago": s.fecha_pago, "Medio": s.medio_pago,
        "Factura": s.factura.numero if s.factura and s.factura.estado == "emitida" else "",
    } for s in lista]
    materiales = [{"Fecha": s.fecha, "Placa": s.placa, "Material": m.descripcion,
                   "Insumo de inventario": m.insumo.nombre if m.insumo else "",
                   "Cantidad": float(m.cantidad), "Valor unitario": float(m.valor_unitario),
                   "Total": m.total,
                   "Costo unitario": float(m.costo_unitario) if m.costo_unitario is not None else None,
                   "Costo total": m.costo_total,
                   "Ganancia": round(m.total - m.costo_total, 2) if m.costo_total is not None else None}
                  for s in lista for m in s.materiales]
    r = resumen_servicios(lista)
    resumen = [
        {"Concepto": "Servicios", "Valor": r["cantidad"]},
        {"Concepto": "Mano de obra", "Valor": r["mano_obra"]},
        {"Concepto": "Materiales (100% propios)", "Valor": r["materiales"]},
        {"Concepto": "Total facturable", "Valor": r["total"]},
        {"Concepto": "Mi parte (mano de obra + materiales)", "Valor": r["propio"]},
        {"Concepto": f"Parte {socio}", "Valor": r["socio"]},
        {"Concepto": f"Parte {socio} de lo ya cobrado", "Valor": r["socio_cobrado"]},
        {"Concepto": "Cobrado", "Valor": r["cobrado"]},
        {"Concepto": "Pendiente de cobro", "Valor": r["pendiente"]},
        {"Concepto": "Costo de materiales usados", "Valor": r["costo_materiales"]},
        {"Concepto": "Mi ganancia (descontando costo de materiales)", "Valor": r["ganancia"]},
        {"Concepto": "Sin facturar", "Valor": r["sin_facturar"]},
    ]
    conceptos = [("Servicios", "cantidad"), ("Total facturable", "total"), ("Mano de obra", "mano_obra"),
                 ("Mi mano de obra", "propio_mano_obra"), (f"Parte {socio}", "socio"),
                 ("Venta materiales", "materiales"), ("Costo materiales", "costo_materiales"),
                 ("Utilidad materiales", "utilidad_materiales"), ("Mi ganancia", "ganancia"),
                 ("Consumibles comprados (gasto)", "consumibles"), ("Ganancia neta", "ganancia_neta"),
                 ("Cobrado", "cobrado"), ("Pendiente de cobro", "pendiente"), ("Sin facturar", "sin_facturar")]
    comparativo = [{"Concepto": lbl, "Lavadas": pano["por_tipo"]["lavada"][k],
                    "Mecánica": pano["por_tipo"]["mecanica"][k], "Total": pano["total"][k]}
                   for lbl, k in conceptos]
    por_mes = [{"Mes": m["label"], "Lavadas (n)": m["tipos"]["lavada"]["cantidad"],
                "Lavadas $": m["tipos"]["lavada"]["total"], "Mecánica (n)": m["tipos"]["mecanica"]["cantidad"],
                "Mecánica $": m["tipos"]["mecanica"]["total"], "Total": m["total"]["total"],
                "Mi ganancia": m["total"]["ganancia"], "Consumibles": m["consumibles"],
                "Ganancia neta": m["ganancia_neta"], "Pendiente cobro": m["total"]["pendiente"],
                "Sin facturar": m["total"]["sin_facturar"]} for m in pano["meses"]]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(resumen).to_excel(xw, sheet_name="Resumen", index=False)
        pd.DataFrame(comparativo).to_excel(xw, sheet_name="Lavadas vs mecánica", index=False)
        pd.DataFrame(por_mes).to_excel(xw, sheet_name="Por mes", index=False)
        pd.DataFrame(filas or [{"Fecha": "Sin servicios"}]).to_excel(xw, sheet_name="Servicios", index=False)
        pd.DataFrame(materiales or [{"Material": "Sin materiales"}]).to_excel(xw, sheet_name="Materiales", index=False)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"Servicios_{rango['desde']}_a_{rango['hasta']}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ── FACTURAS ─────────────────────────────────────────────────────────────────

@parq_serv_bp.route("/facturas")
@login_required
def facturas():
    _require(PERMISO)
    anio, mes = _mes_param()
    ini, fin = _rango_mes(anio, mes)
    lista = ParqFactura.query.filter(ParqFactura.fecha >= ini, ParqFactura.fecha < fin)\
        .order_by(ParqFactura.consecutivo.desc()).all()
    total = sum(float(f.total) for f in lista if f.estado == "emitida")
    return render_template("parqueadero/facturas.html", lista=lista, total=total,
                           mes_param=f"{anio}-{mes:02d}", cop=_cop)


def _lineas_servicio(s: ParqServicio):
    """Renglones que un servicio aporta a la factura (cada uno con su fecha)."""
    base = {"fecha": s.fecha, "servicio_id": s.id, "placa": s.placa}
    if s.tipo == "lavada":
        lineas = [dict(base, seccion="lavada", descripcion=s.descripcion or "Lavada",
                       cantidad=1, valor_unitario=float(s.valor_mano_obra or 0))]
        for m in s.materiales:
            lineas.append(dict(base, seccion="lavada", descripcion=m.descripcion,
                               cantidad=float(m.cantidad), valor_unitario=float(m.valor_unitario)))
        return lineas
    # Mecánica: siempre lleva el renglón de mano de obra (guarda el km y el trabajo realizado)
    lineas = [dict(base, seccion="mano_obra", descripcion="Mano de obra", cantidad=1,
                   valor_unitario=float(s.valor_mano_obra or 0), kilometraje=s.kilometraje,
                   detalle=s.descripcion)]
    for m in s.materiales:
        lineas.append(dict(base, seccion="material", descripcion=m.descripcion, kilometraje=s.kilometraje,
                           cantidad=float(m.cantidad), valor_unitario=float(m.valor_unitario)))
    return lineas


def _item(orden, l):
    """Crea el renglón de factura a partir de un dict de línea."""
    t = round(l["cantidad"] * l["valor_unitario"], 2)
    return ParqFacturaItem(orden=orden, fecha=l.get("fecha"), descripcion=l["descripcion"][:300],
                           cantidad=l["cantidad"], valor_unitario=l["valor_unitario"], total=t,
                           seccion=l.get("seccion") or "otro", servicio_id=l.get("servicio_id"),
                           placa=l.get("placa") or None, kilometraje=l.get("kilometraje") or None,
                           detalle=(l.get("detalle") or None))


def _opciones_desde_form(f, defecto=None):
    """Lee del formulario qué partes mostrar (op_<clave>) y los datos adicionales (dato_label / dato_valor).
    Si el formulario no trae la sección de opciones, devuelve `defecto`."""
    if f.get("op_enviado") != "1":
        return defecto
    d = {k: f.get(f"op_{k}") == "1" for k in FACTURA_OPCIONES}
    d["datos"] = [{"label": (l or "").strip(), "valor": (v or "").strip()}
                  for l, v in zip_longest(f.getlist("dato_label"), f.getlist("dato_valor"), fillvalue="")
                  if (l or "").strip() or (v or "").strip()]
    return json.dumps(leer_opciones_factura(json.dumps(d)), ensure_ascii=False)


@parq_serv_bp.route("/facturas/nueva", methods=["GET", "POST"])
@login_required
def nueva_factura():
    _require(PERMISO)
    cfg = ParqFacturaConfig.obtener()

    if request.method == "POST":
        ids = [int(i) for i in request.form.getlist("servicio_id") if i.isdigit()]
        servicios = ParqServicio.query.filter(ParqServicio.id.in_(ids),
                                              ParqServicio.eliminado == False,  # noqa: E712
                                              ParqServicio.factura_id.is_(None)).all() if ids else []
        extras = []
        for d_, c_, v_, f_ in zip(request.form.getlist("extra_desc"), request.form.getlist("extra_cant"),
                                  request.form.getlist("extra_valor"), request.form.getlist("extra_fecha")):
            if (d_ or "").strip() and _num(v_) > 0:
                try:
                    fx = date.fromisoformat(f_) if f_ else None
                except ValueError:
                    fx = None
                extras.append({"fecha": fx, "descripcion": d_.strip()[:300],
                               "cantidad": _num(c_, 1.0) or 1.0, "valor_unitario": _num(v_)})
        nombre = (request.form.get("cliente_nombre") or "").strip()
        if not nombre:
            flash("El nombre del cliente es obligatorio.", "danger")
            return redirect(request.referrer or url_for("parq_servicios.nueva_factura"))
        if not servicios and not extras:
            flash("Selecciona al menos un servicio o agrega un renglón.", "danger")
            return redirect(request.referrer or url_for("parq_servicios.nueva_factura"))
        try:
            fecha = date.fromisoformat(request.form.get("fecha") or "")
        except ValueError:
            fecha = date.today()

        # Consecutivo con bloqueo para que dos usuarios no tomen el mismo número
        cfg = db.session.query(ParqFacturaConfig).filter_by(id=1).with_for_update().first()
        consecutivo = cfg.siguiente_consecutivo
        numero = f"{cfg.prefijo}-{consecutivo:05d}" if cfg.prefijo else f"{consecutivo:05d}"
        while ParqFactura.query.filter_by(numero=numero).first():
            consecutivo += 1
            numero = f"{cfg.prefijo}-{consecutivo:05d}" if cfg.prefijo else f"{consecutivo:05d}"

        fac = ParqFactura(
            numero=numero, consecutivo=consecutivo, fecha=fecha, cliente_nombre=nombre[:200],
            cliente_documento=(request.form.get("cliente_documento") or "").strip()[:40] or None,
            cliente_telefono=(request.form.get("cliente_telefono") or "").strip()[:30] or None,
            cliente_direccion=(request.form.get("cliente_direccion") or "").strip()[:200] or None,
            placa=_placa(request.form.get("placa")) or None,
            forma_pago=request.form.get("forma_pago") or "contado",
            observaciones=(request.form.get("observaciones") or "").strip() or None,
            creado_por=_usuario(), emisor_json=json.dumps(cfg.emisor(), ensure_ascii=False),
            opciones_json=_opciones_desde_form(request.form),
        )
        if request.form.get("guardar_modelo") == "1" and fac.opciones_json:
            cfg.plantilla_json = fac.opciones_json
        lineas = []
        for s in sorted(servicios, key=lambda x: (x.fecha, x.id)):
            lineas.extend(_lineas_servicio(s))
            s.factura = fac
        lineas.extend(extras)
        for i, l in enumerate(lineas):
            fac.items.append(_item(i, l))
        fac.total = round(sum(float(it.total) for it in fac.items), 2)
        cfg.siguiente_consecutivo = consecutivo + 1
        db.session.add(fac)
        db.session.commit()
        flash(f"{cfg.titulo_documento} {fac.numero} generada por {_cop(fac.total)}.", "success")
        return redirect(url_for("parq_servicios.ver_factura", fid=fac.id))

    # GET: servicios sin facturar para elegir
    placa = _placa(request.args.get("placa", ""))
    desde = request.args.get("desde") or ""
    hasta = request.args.get("hasta") or ""
    preseleccion = {int(i) for i in request.args.getlist("ids") if i.isdigit()}
    query = ParqServicio.query.filter(ParqServicio.eliminado == False,  # noqa: E712
                                      ParqServicio.factura_id.is_(None))
    if placa:
        query = query.filter(ParqServicio.placa.contains(placa))
    try:
        if desde:
            query = query.filter(ParqServicio.fecha >= date.fromisoformat(desde))
        if hasta:
            query = query.filter(ParqServicio.fecha <= date.fromisoformat(hasta))
    except ValueError:
        pass
    if preseleccion and not (placa or desde or hasta):
        query = query.filter(ParqServicio.id.in_(preseleccion))
    disponibles = query.order_by(ParqServicio.fecha, ParqServicio.id).limit(300).all()

    # Datos del cliente sugeridos
    sug = {"nombre": "", "telefono": "", "documento": "", "placa": placa}
    ref = next((s for s in disponibles if s.id in preseleccion), disponibles[0] if disponibles else None)
    if ref:
        sug["placa"] = ref.placa
        sug["nombre"] = ref.cliente_nombre or (ref.cliente.nombre if ref.cliente else "")
        sug["telefono"] = ref.cliente_telefono or (ref.cliente.telefono if ref.cliente else "") or ""
        sug["documento"] = (ref.cliente.cedula if ref.cliente else "") or ""

    return render_template(
        "parqueadero/factura_nueva.html", disponibles=disponibles, preseleccion=preseleccion,
        placa=placa, desde=desde, hasta=hasta, sug=sug, cfg=cfg, cop=_cop, hoy=date.today(),
        servicios_json={s.id: {"total": s.total, "placa": s.placa} for s in disponibles},
        op=cfg.plantilla(), opciones_def=FACTURA_OPCIONES,
    )


@parq_serv_bp.route("/facturas/<int:fid>")
@login_required
def ver_factura(fid):
    _require(PERMISO)
    fac = db.session.get(ParqFactura, fid) or abort(404)
    emisor = json.loads(fac.emisor_json or "{}")
    return render_template("parqueadero/factura_ver.html", f=fac, emisor=emisor, cop=_cop,
                           op=fac.opciones(ParqFacturaConfig.obtener()))


@parq_serv_bp.route("/facturas/<int:fid>/editar", methods=["GET", "POST"])
@login_required
def editar_factura(fid):
    _require(PERMISO)
    fac = db.session.get(ParqFactura, fid) or abort(404)
    cfg = ParqFacturaConfig.obtener()
    if fac.estado == "anulada":
        flash("Una factura anulada no se puede editar.", "warning")
        return redirect(url_for("parq_servicios.ver_factura", fid=fid))

    if request.method == "POST":
        f = request.form
        nombre = (f.get("cliente_nombre") or "").strip()
        if not nombre:
            flash("El nombre del cliente es obligatorio.", "danger")
            return redirect(url_for("parq_servicios.editar_factura", fid=fid))
        lineas = []
        for fx, d_, c_, v_, sec, sid, pl, km, det in zip_longest(
                f.getlist("it_fecha"), f.getlist("it_desc"), f.getlist("it_cant"), f.getlist("it_valor"),
                f.getlist("it_seccion"), f.getlist("it_servicio"), f.getlist("it_placa"),
                f.getlist("it_km"), f.getlist("it_detalle"), fillvalue=""):
            if not (d_ or "").strip():
                continue
            try:
                fx = date.fromisoformat(fx) if fx else None
            except ValueError:
                fx = None
            lineas.append({"fecha": fx, "descripcion": d_.strip(), "cantidad": _num(c_, 1.0) or 1.0,
                           "valor_unitario": _num(v_), "seccion": sec or None,
                           "servicio_id": int(sid) if (sid or "").isdigit() else None,
                           "placa": _placa(pl), "kilometraje": int(_num(km)) or None,
                           "detalle": (det or "").strip()})
        if not lineas:
            flash("La factura debe tener al menos un renglón.", "danger")
            return redirect(url_for("parq_servicios.editar_factura", fid=fid))
        try:
            fac.fecha = date.fromisoformat(f.get("fecha") or "")
        except ValueError:
            pass
        fac.cliente_nombre = nombre[:200]
        fac.cliente_documento = (f.get("cliente_documento") or "").strip()[:40] or None
        fac.cliente_telefono = (f.get("cliente_telefono") or "").strip()[:30] or None
        fac.cliente_direccion = (f.get("cliente_direccion") or "").strip()[:200] or None
        fac.placa = _placa(f.get("placa")) or None
        fac.forma_pago = f.get("forma_pago") or fac.forma_pago or "contado"
        fac.observaciones = (f.get("observaciones") or "").strip() or None
        fac.opciones_json = _opciones_desde_form(f, fac.opciones_json)
        agrupada = fac.agrupada
        fac.items.clear()
        db.session.flush()
        for i, l in enumerate(lineas):
            it = _item(i, l)
            if not agrupada and not l["seccion"]:
                it.seccion = None          # factura antigua: sigue como lista plana
            fac.items.append(it)
        fac.total = round(sum(float(it.total) for it in fac.items), 2)
        fac.editado_por, fac.editado_en = _usuario(), datetime.now()
        if f.get("guardar_modelo") == "1":
            cfg.plantilla_json = fac.opciones_json
        db.session.commit()
        flash(f"Factura {fac.numero} actualizada"
              + (" y guardada como modelo para las próximas." if f.get("guardar_modelo") == "1" else "."), "success")
        return redirect(url_for("parq_servicios.ver_factura", fid=fid))

    return render_template("parqueadero/factura_editar.html", f=fac, cfg=cfg, cop=_cop,
                           op=fac.opciones(cfg), opciones_def=FACTURA_OPCIONES)


@parq_serv_bp.route("/facturas/<int:fid>/anular", methods=["POST"])
@login_required
def anular_factura(fid):
    _require("parqueadero.eliminar")
    fac = db.session.get(ParqFactura, fid) or abort(404)
    if fac.estado == "anulada":
        flash("La factura ya estaba anulada.", "warning")
    else:
        fac.estado = "anulada"
        fac.anulada_por, fac.anulada_en = _usuario(), datetime.now()
        fac.motivo_anulacion = (request.form.get("motivo") or "").strip()[:300] or None
        for s in list(fac.servicios):
            s.factura_id = None          # los servicios quedan libres para volver a facturar
        db.session.commit()
        flash(f"Factura {fac.numero} anulada. Sus servicios quedaron disponibles para facturar.", "success")
    return redirect(url_for("parq_servicios.ver_factura", fid=fid))


# ── CONFIGURACIÓN ────────────────────────────────────────────────────────────

@parq_serv_bp.route("/facturacion/configuracion", methods=["GET", "POST"])
@login_required
def config_factura():
    _require(PERMISO)
    cfg = ParqFacturaConfig.obtener()
    if request.method == "POST":
        f = request.form
        nombre = (f.get("nombre_negocio") or "").strip()
        if not nombre:
            flash("El nombre del negocio es obligatorio.", "danger")
            return redirect(url_for("parq_servicios.config_factura"))
        pct = _num(f.get("pct_propio"), 60)
        if not 0 <= pct <= 100:
            flash("El porcentaje propio debe estar entre 0 y 100.", "danger")
            return redirect(url_for("parq_servicios.config_factura"))
        sig = int(_num(f.get("siguiente_consecutivo"), cfg.siguiente_consecutivo))
        if sig < 1:
            flash("El siguiente número de factura debe ser mayor a cero.", "danger")
            return redirect(url_for("parq_servicios.config_factura"))
        cfg.nombre_negocio = nombre[:200]
        for campo, largo in (("nit", 40), ("direccion", 200), ("ciudad", 100), ("telefono", 60),
                             ("correo", 120)):
            setattr(cfg, campo, (f.get(campo) or "").strip()[:largo] or None)
        cfg.titulo_documento = (f.get("titulo_documento") or "Factura de venta").strip()[:60]
        cfg.prefijo = re.sub(r"[^A-Za-z0-9]", "", f.get("prefijo") or "")[:10].upper()
        cfg.siguiente_consecutivo = sig
        cfg.nota_legal = (f.get("nota_legal") or "").strip() or None
        cfg.pie_pagina = (f.get("pie_pagina") or "").strip() or None
        cfg.pct_propio = pct
        cfg.nombre_socio = (f.get("nombre_socio") or "Socio").strip()[:100]
        cfg.plantilla_json = _opciones_desde_form(f, cfg.plantilla_json)
        cfg.actualizado_por = _usuario()
        db.session.commit()
        flash("Configuración guardada. El nuevo porcentaje aplica a los servicios que se registren desde ahora.",
              "success")
        return redirect(url_for("parq_servicios.config_factura"))
    ultima = ParqFactura.query.order_by(ParqFactura.consecutivo.desc()).first()
    return render_template("parqueadero/factura_config.html", cfg=cfg, ultima=ultima,
                           op=cfg.plantilla(), opciones_def=FACTURA_OPCIONES)


@parq_serv_bp.route("/api/servicios/cliente")
@login_required
def api_cliente_por_placa():
    """Autocompleta nombre y teléfono si la placa es de un cliente registrado o tuvo servicios."""
    _require(PERMISO)
    placa = _placa(request.args.get("placa"))
    if not placa:
        return jsonify({})
    c = ParqCliente.query.filter_by(placa=placa).first()
    if c:
        return jsonify({"nombre": c.nombre, "telefono": c.telefono or "", "documento": c.cedula or ""})
    s = ParqServicio.query.filter_by(placa=placa, eliminado=False)\
        .order_by(ParqServicio.id.desc()).first()
    if s:
        return jsonify({"nombre": s.cliente_nombre or "", "telefono": s.cliente_telefono or "",
                        "documento": ""})
    return jsonify({})
