"""
Parqueadero — registro de lavadas y mecánica, reparto 60/40 con el socio y facturación.
"""
import io
import json
import re
from datetime import date, datetime

import pandas as pd
from flask import (Blueprint, render_template, request, redirect, url_for,
                   flash, abort, send_file, jsonify)
from flask_login import login_required, current_user

from app.extensions import db
from app.models.parq_cliente import ParqCliente
from app.models.parq_servicio import (ParqServicio, ParqServicioMaterial, ParqFactura,
                                      ParqFacturaItem, ParqFacturaConfig)
from app.routes.parqueadero import _cop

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


def resumen_servicios(lista):
    """Totales de una lista de servicios para los KPIs y el Excel."""
    r = {"cantidad": len(lista), "mano_obra": 0.0, "materiales": 0.0, "total": 0.0,
         "propio": 0.0, "socio": 0.0, "cobrado": 0.0, "pendiente": 0.0,
         "socio_cobrado": 0.0, "lavadas": 0, "mecanica": 0}
    for s in lista:
        r["mano_obra"] += float(s.valor_mano_obra or 0)
        r["materiales"] += float(s.valor_materiales or 0)
        r["total"] += s.total
        r["propio"] += s.ingreso_propio
        r["socio"] += s.parte_socio
        if s.pagado:
            r["cobrado"] += s.total
            r["socio_cobrado"] += s.parte_socio
        else:
            r["pendiente"] += s.total
        r["lavadas" if s.tipo == "lavada" else "mecanica"] += 1
    return r


# ── LISTADO ──────────────────────────────────────────────────────────────────

@parq_serv_bp.route("/servicios")
@login_required
def servicios():
    _require(PERMISO)
    anio, mes = _mes_param()
    ini, fin = _rango_mes(anio, mes)
    tipo = request.args.get("tipo", "")
    estado = request.args.get("estado", "")
    q = _placa(request.args.get("q", ""))

    query = ParqServicio.query.filter(ParqServicio.eliminado == False,  # noqa: E712
                                      ParqServicio.fecha >= ini, ParqServicio.fecha < fin)
    if tipo in TIPOS:
        query = query.filter(ParqServicio.tipo == tipo)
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
        mes_param=f"{anio}-{mes:02d}", tipo=tipo, estado=estado, q=q, tipos=TIPOS,
        cfg=cfg, cop=_cop, hoy=date.today(), nav_tipo=tipo,
    )


# ── CREAR / EDITAR ───────────────────────────────────────────────────────────

def _guardar_desde_form(s: ParqServicio):
    """Llena el servicio con los datos del formulario. Devuelve mensaje de error o None."""
    f = request.form
    tipo = f.get("tipo", s.tipo)
    if tipo not in TIPOS:
        return "Tipo de servicio no válido."
    placa = _placa(f.get("placa"))
    if not placa:
        return "La placa es obligatoria."
    try:
        fecha = date.fromisoformat(f.get("fecha", ""))
    except ValueError:
        return "La fecha no es válida."
    mano_obra = _num(f.get("valor_mano_obra"))
    if mano_obra < 0:
        return "El valor no puede ser negativo."

    # Materiales (solo mecánica)
    materiales = []
    if tipo == "mecanica":
        descs = f.getlist("mat_desc")
        cants = f.getlist("mat_cant")
        vals = f.getlist("mat_valor")
        for d_, c_, v_ in zip(descs, cants, vals):
            d_ = (d_ or "").strip()
            if not d_ and not _num(v_):
                continue
            if not d_:
                return "Cada material debe tener una descripción."
            materiales.append((d_[:200], _num(c_, 1.0) or 1.0, _num(v_)))
    if mano_obra <= 0 and not materiales:
        return "Ingresa el valor del servicio."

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

    s.materiales.clear()
    for d_, c_, v_ in materiales:
        s.materiales.append(ParqServicioMaterial(descripcion=d_, cantidad=c_, valor_unitario=v_))
    s.valor_materiales = round(sum(c_ * v_ for _, c_, v_ in materiales), 2)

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
    return None


@parq_serv_bp.route("/servicios/nuevo", methods=["GET", "POST"])
@login_required
def nuevo_servicio():
    _require(PERMISO)
    tipo = request.values.get("tipo", "lavada")
    if tipo not in TIPOS:
        tipo = "lavada"
    s = ParqServicio(tipo=tipo, fecha=date.today(), aplica_reparto=True)
    if request.method == "POST":
        error = _guardar_desde_form(s)
        if error:
            flash(error, "danger")
        else:
            s.registrado_por = _usuario()
            db.session.add(s)
            db.session.commit()
            flash(f"{s.tipo_label} registrada: {s.placa} por {_cop(s.total)}.", "success")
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
        error = _guardar_desde_form(s)
        if error:
            flash(error, "danger")
            db.session.rollback()
            s = db.session.get(ParqServicio, sid)
        else:
            db.session.commit()
            flash("Servicio actualizado.", "success")
            return redirect(url_for("parq_servicios.servicios", tipo=s.tipo,
                                    mes=s.fecha.strftime("%Y-%m")))
    return _render_form(s)


def _render_form(s):
    cfg = ParqFacturaConfig.obtener()
    clientes = {c.placa: {"nombre": c.nombre, "telefono": c.telefono or ""}
                for c in ParqCliente.query.filter_by(activo=True).all()}
    return render_template("parqueadero/servicio_form.html", s=s, cfg=cfg, tipos=TIPOS,
                           clientes=clientes, cop=_cop, hoy=date.today(), nav_tipo=s.tipo)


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
    db.session.commit()
    flash("Servicio eliminado.", "success")
    return redirect(request.referrer or url_for("parq_servicios.servicios"))


# ── EXPORTAR ─────────────────────────────────────────────────────────────────

@parq_serv_bp.route("/servicios/exportar")
@login_required
def exportar_servicios():
    _require(PERMISO)
    anio, mes = _mes_param()
    ini, fin = _rango_mes(anio, mes)
    lista = ParqServicio.query.filter(ParqServicio.eliminado == False,  # noqa: E712
                                      ParqServicio.fecha >= ini, ParqServicio.fecha < fin)\
        .order_by(ParqServicio.fecha, ParqServicio.id).all()
    cfg = ParqFacturaConfig.obtener()
    socio = cfg.nombre_socio or "Socio"
    filas = [{
        "Fecha": s.fecha, "Tipo": s.tipo_label, "Placa": s.placa, "Cliente": s.cliente_nombre,
        "Descripción": s.descripcion, "Kilometraje": s.kilometraje,
        "Mano de obra": float(s.valor_mano_obra or 0), "Materiales": float(s.valor_materiales or 0),
        "Total": s.total, "Reparto": f"{float(s.pct_propio):g}/{100 - float(s.pct_propio):g}" if s.aplica_reparto else "No",
        "Mi parte": s.ingreso_propio, f"Parte {socio}": s.parte_socio,
        "Pagado": "Sí" if s.pagado else "No", "Fecha pago": s.fecha_pago, "Medio": s.medio_pago,
        "Factura": s.factura.numero if s.factura and s.factura.estado == "emitida" else "",
    } for s in lista]
    materiales = [{"Fecha": s.fecha, "Placa": s.placa, "Material": m.descripcion,
                   "Cantidad": float(m.cantidad), "Valor unitario": float(m.valor_unitario),
                   "Total": m.total} for s in lista for m in s.materiales]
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
    ]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(resumen).to_excel(xw, sheet_name="Resumen", index=False)
        pd.DataFrame(filas or [{"Fecha": "Sin servicios"}]).to_excel(xw, sheet_name="Servicios", index=False)
        pd.DataFrame(materiales or [{"Material": "Sin materiales"}]).to_excel(xw, sheet_name="Materiales", index=False)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"Servicios_{anio}-{mes:02d}.xlsx",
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
    lineas = []
    km = f" · Km {s.kilometraje:,}".replace(",", ".") if s.kilometraje else ""
    desc = s.descripcion or ("Lavada" if s.tipo == "lavada" else "Servicio de mecánica")
    if float(s.valor_mano_obra or 0) > 0:
        prefijo = "Lavada" if s.tipo == "lavada" else "Mano de obra"
        texto = desc if desc.lower().startswith(prefijo.lower()) else f"{prefijo}: {desc}"
        lineas.append({"fecha": s.fecha, "descripcion": f"{texto} ({s.placa}{km})",
                       "cantidad": 1, "valor_unitario": float(s.valor_mano_obra)})
    for m in s.materiales:
        lineas.append({"fecha": s.fecha, "descripcion": f"Material: {m.descripcion} ({s.placa})",
                       "cantidad": float(m.cantidad), "valor_unitario": float(m.valor_unitario)})
    return lineas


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
        )
        lineas = []
        for s in sorted(servicios, key=lambda x: (x.fecha, x.id)):
            lineas.extend(_lineas_servicio(s))
            s.factura = fac
        lineas.extend(extras)
        total = 0.0
        for i, l in enumerate(lineas):
            t = round(l["cantidad"] * l["valor_unitario"], 2)
            total += t
            fac.items.append(ParqFacturaItem(orden=i, fecha=l["fecha"], descripcion=l["descripcion"][:300],
                                             cantidad=l["cantidad"], valor_unitario=l["valor_unitario"],
                                             total=t))
        fac.total = round(total, 2)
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
    )


@parq_serv_bp.route("/facturas/<int:fid>")
@login_required
def ver_factura(fid):
    _require(PERMISO)
    fac = db.session.get(ParqFactura, fid) or abort(404)
    emisor = json.loads(fac.emisor_json or "{}")
    return render_template("parqueadero/factura_ver.html", f=fac, emisor=emisor, cop=_cop)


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
        cfg.actualizado_por = _usuario()
        db.session.commit()
        flash("Configuración guardada. El nuevo porcentaje aplica a los servicios que se registren desde ahora.",
              "success")
        return redirect(url_for("parq_servicios.config_factura"))
    ultima = ParqFactura.query.order_by(ParqFactura.consecutivo.desc()).first()
    return render_template("parqueadero/factura_config.html", cfg=cfg, ultima=ultima)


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
