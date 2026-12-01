"""
Parqueadero — inventario de insumos para mecánica y lavadas.

Compras suben el stock y recalculan el costo promedio; los materiales usados en una mecánica
lo descuentan (ver app/services/parq_inventario_service.py). Los insumos de consumo libre
(ej. grasa y lubricante de cadena) no se descuentan: su compra se toma como gasto.
"""
import io
from datetime import date

import pandas as pd
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort, send_file
from flask_login import login_required

from app.extensions import db
from app.models.parq_servicio import ParqInsumo, ParqInsumoMov
from app.routes.parqueadero import _cop
from app.routes.parq_servicios import _require, _usuario, _num, _fecha, _rango_param, PERMISO
from app.services.parq_inventario_service import recalcular_insumo

parq_inv_bp = Blueprint("parq_inventario", __name__, url_prefix="/parqueadero/inventario")

AREAS = {"mecanica": "Mecánica", "lavada": "Lavadas", "general": "General"}
UNIDADES = ["und", "galón", "litro", "cuarto", "ml", "kg", "g", "metro", "par", "juego", "tarro", "frasco"]


def _f(v):
    return float(v or 0)


def _nombre_repetido(nombre, excluir_id=None):
    q = ParqInsumo.query.filter(db.func.lower(ParqInsumo.nombre) == nombre.lower())
    if excluir_id:
        q = q.filter(ParqInsumo.id != excluir_id)
    return q.first() is not None


# ── LISTADO ──────────────────────────────────────────────────────────────────

@parq_inv_bp.route("")
@login_required
def inventario():
    _require(PERMISO)
    area = request.args.get("area", "")
    estado = request.args.get("estado", "")
    q = (request.args.get("q") or "").strip()

    query = ParqInsumo.query
    if estado == "inactivos":
        query = query.filter(ParqInsumo.activo == False)  # noqa: E712
    else:
        query = query.filter(ParqInsumo.activo == True)  # noqa: E712
    if area in AREAS:
        query = query.filter(ParqInsumo.area == area)
    if q:
        query = query.filter(ParqInsumo.nombre.ilike(f"%{q}%") | ParqInsumo.categoria.ilike(f"%{q}%"))
    lista = query.order_by(ParqInsumo.area, ParqInsumo.nombre).all()
    if estado == "bajo":
        lista = [i for i in lista if i.bajo_minimo]

    activos = ParqInsumo.query.filter_by(activo=True).all()
    hoy = date.today()
    compras_mes = db.session.query(db.func.coalesce(db.func.sum(ParqInsumoMov.valor_total), 0))\
        .filter(ParqInsumoMov.tipo == "compra", ParqInsumoMov.fecha >= hoy.replace(day=1)).scalar()
    total_comprado = db.session.query(db.func.coalesce(db.func.sum(ParqInsumoMov.valor_total), 0))\
        .filter(ParqInsumoMov.tipo == "compra").scalar()
    kpi = {
        "valor": sum(i.valor_stock for i in activos),
        "valor_desc": sum(i.valor_stock for i in activos if i.descontable),
        "valor_libre": sum(i.valor_stock for i in activos if not i.descontable),
        "total_comprado": float(total_comprado or 0),
        "activos": len(activos),
        "bajo": sum(1 for i in activos if i.bajo_minimo),
        "negativos": sum(1 for i in activos if i.descontable and _f(i.stock) < 0),
        "libres": sum(1 for i in activos if not i.descontable),
        "compras_mes": float(compras_mes or 0),
    }
    movs = ParqInsumoMov.query.order_by(ParqInsumoMov.id.desc()).limit(25).all()
    return render_template("parqueadero/inventario.html", lista=lista, kpi=kpi, movs=movs,
                           area=area, estado=estado, q=q, areas=AREAS, cop=_cop, nav_tipo="inventario")


# ── CREAR / EDITAR INSUMO ────────────────────────────────────────────────────

def _form_insumo(ins: ParqInsumo, nuevo: bool):
    f = request.form
    nombre = " ".join((f.get("nombre") or "").split())[:150]
    if not nombre:
        return "El nombre es obligatorio."
    if _nombre_repetido(nombre, ins.id):
        return f"Ya existe un insumo llamado «{nombre}»."
    area = f.get("area") if f.get("area") in AREAS else "mecanica"
    precio = _num(f.get("precio_venta"))
    minimo = _num(f.get("stock_minimo"))
    if precio < 0 or minimo < 0:
        return "Los valores no pueden ser negativos."

    ins.nombre = nombre
    ins.area = area
    ins.categoria = (f.get("categoria") or "").strip()[:60] or None
    ins.unidad = (f.get("unidad") or "und").strip()[:20] or "und"
    ins.descontable = f.get("descontable") == "1"
    ins.precio_venta = precio
    ins.stock_minimo = minimo
    ins.notas = (f.get("notas") or "").strip() or None
    if not nuevo:
        ins.activo = bool(f.get("activo"))

    tiene_compras = ins.id and ParqInsumoMov.query.filter_by(insumo_id=ins.id, tipo="compra").first()
    costo = _num(f.get("costo_unitario"))
    if costo < 0:
        return "El costo no puede ser negativo."
    if not tiene_compras and f.get("costo_unitario", "").strip():
        ins.costo_promedio = costo          # costo de referencia mientras no haya compras

    if nuevo:
        ins.creado_por = _usuario()
        db.session.add(ins)
        cant = _num(f.get("stock_inicial"))
        if cant < 0:
            return "El stock inicial no puede ser negativo."
        if cant > 0:
            db.session.flush()
            db.session.add(ParqInsumoMov(
                insumo_id=ins.id, fecha=_fecha(f.get("fecha_inicial")) or date.today(), tipo="compra",
                cantidad=cant, costo_unitario=costo, valor_total=round(cant * costo, 2),
                proveedor=None, observaciones="Inventario inicial", usuario=_usuario()))
            recalcular_insumo(ins)
    return None


@parq_inv_bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo_insumo():
    _require(PERMISO)
    ins = ParqInsumo(area=request.args.get("area", "mecanica"), unidad="und", descontable=True, activo=True)
    if request.method == "POST":
        error = _form_insumo(ins, nuevo=True)
        if error:
            db.session.rollback()
            flash(error, "danger")
        else:
            db.session.commit()
            flash(f"Insumo «{ins.nombre}» creado.", "success")
            if request.form.get("otro"):
                return redirect(url_for("parq_inventario.nuevo_insumo", area=ins.area))
            return redirect(url_for("parq_inventario.inventario"))
    return render_template("parqueadero/insumo_form.html", ins=ins, areas=AREAS, unidades=UNIDADES,
                           tiene_compras=False, hoy=date.today(), cop=_cop, nav_tipo="inventario")


@parq_inv_bp.route("/<int:iid>/editar", methods=["GET", "POST"])
@login_required
def editar_insumo(iid):
    _require(PERMISO)
    ins = db.session.get(ParqInsumo, iid) or abort(404)
    if request.method == "POST":
        antes = ins.descontable
        error = _form_insumo(ins, nuevo=False)
        if error:
            db.session.rollback()
            flash(error, "danger")
            ins = db.session.get(ParqInsumo, iid)
        else:
            db.session.commit()
            msg = "Insumo actualizado."
            if antes != ins.descontable:
                msg += (" Desde ahora se descuenta del stock al usarlo." if ins.descontable else
                        " Desde ahora es de consumo libre: no se descuenta al usarlo.")
                msg += " Los servicios ya registrados no cambian."
            flash(msg, "success")
            return redirect(url_for("parq_inventario.ver_insumo", iid=ins.id))
    tiene_compras = ParqInsumoMov.query.filter_by(insumo_id=ins.id, tipo="compra").first() is not None
    return render_template("parqueadero/insumo_form.html", ins=ins, areas=AREAS, unidades=UNIDADES,
                           tiene_compras=tiene_compras, hoy=date.today(), cop=_cop, nav_tipo="inventario")


# ── DETALLE (KARDEX) Y AJUSTE ────────────────────────────────────────────────

@parq_inv_bp.route("/<int:iid>")
@login_required
def ver_insumo(iid):
    _require(PERMISO)
    ins = db.session.get(ParqInsumo, iid) or abort(404)
    movs = ParqInsumoMov.query.filter_by(insumo_id=iid)\
        .order_by(ParqInsumoMov.fecha.desc(), ParqInsumoMov.id.desc()).limit(300).all()
    comprado = sum(_f(m.cantidad) for m in movs if m.tipo == "compra")
    gastado = sum(_f(m.valor_total) for m in movs if m.tipo == "compra")
    usado = -sum(_f(m.cantidad) for m in movs if m.tipo == "consumo")
    from app.models.parq_servicio import ParqServicioMaterial, ParqServicio
    ventas = db.session.query(ParqServicioMaterial).join(ParqServicio)\
        .filter(ParqServicioMaterial.insumo_id == iid, ParqServicio.eliminado == False).all()  # noqa: E712
    vendido = sum(m.total for m in ventas)
    costo_vendido = sum(m.costo_total or 0 for m in ventas)
    return render_template("parqueadero/insumo_ver.html", ins=ins, movs=movs, hoy=date.today(),
                           comprado=comprado, gastado=gastado, usado=usado, usos=len(ventas),
                           vendido=vendido, costo_vendido=costo_vendido, cop=_cop, nav_tipo="inventario")


@parq_inv_bp.route("/<int:iid>/ajuste", methods=["POST"])
@login_required
def ajustar_insumo(iid):
    _require(PERMISO)
    ins = db.session.get(ParqInsumo, iid) or abort(404)
    txt = (request.form.get("stock_real") or "").strip()
    if not txt:
        flash("Indica cuánto hay realmente.", "danger")
        return redirect(url_for("parq_inventario.ver_insumo", iid=iid))
    real = _num(txt)
    if real < 0:
        flash("El conteo no puede ser negativo.", "danger")
        return redirect(url_for("parq_inventario.ver_insumo", iid=iid))
    dif = round(real - _f(ins.stock), 2)
    if dif == 0:
        flash("El conteo coincide con el sistema; no se hizo ajuste.", "success")
        return redirect(url_for("parq_inventario.ver_insumo", iid=iid))
    fecha = _fecha(request.form.get("fecha")) or date.today()
    db.session.add(ParqInsumoMov(
        insumo_id=iid, fecha=fecha, tipo="ajuste", cantidad=dif, costo_unitario=_f(ins.costo_promedio),
        valor_total=round(dif * _f(ins.costo_promedio), 2), usuario=_usuario(),
        observaciones=(request.form.get("motivo") or "Conteo físico").strip()[:300]))
    recalcular_insumo(ins)
    db.session.commit()
    flash(f"Ajuste registrado ({dif:+g} {ins.unidad}). Stock actual: {_f(ins.stock):g}.", "success")
    return redirect(url_for("parq_inventario.ver_insumo", iid=iid))


@parq_inv_bp.route("/movimientos/<int:mid>/eliminar", methods=["POST"])
@login_required
def eliminar_movimiento(mid):
    _require("parqueadero.eliminar")
    mov = db.session.get(ParqInsumoMov, mid) or abort(404)
    if mov.tipo == "consumo":
        flash("Los usos en servicios se corrigen editando o eliminando el servicio.", "danger")
        return redirect(request.referrer or url_for("parq_inventario.ver_insumo", iid=mov.insumo_id))
    ins = mov.insumo
    db.session.delete(mov)
    recalcular_insumo(ins)
    db.session.commit()
    flash(f"Movimiento eliminado. {ins.nombre}: stock {_f(ins.stock):g}, costo {_cop(ins.costo_promedio)}.",
          "success")
    return redirect(request.referrer or url_for("parq_inventario.ver_insumo", iid=ins.id))


# ── COMPRAS ──────────────────────────────────────────────────────────────────

@parq_inv_bp.route("/compras")
@login_required
def compras():
    _require(PERMISO)
    rango = _rango_param()
    lista = ParqInsumoMov.query.filter(ParqInsumoMov.tipo == "compra",
                                       ParqInsumoMov.fecha >= rango["ini"], ParqInsumoMov.fecha <= rango["fin"])\
        .order_by(ParqInsumoMov.fecha.desc(), ParqInsumoMov.id.desc()).all()
    tot = {"total": 0.0, "descontable": 0.0, "libre": 0.0, "lavada": 0.0, "mecanica": 0.0, "general": 0.0}
    for m in lista:
        v = _f(m.valor_total)
        tot["total"] += v
        tot["descontable" if m.insumo.descontable else "libre"] += v
        tot[m.insumo.area if m.insumo.area in AREAS else "general"] += v
    return render_template("parqueadero/compras.html", lista=lista, tot=tot, rango=rango,
                           cop=_cop, nav_tipo="inventario")


@parq_inv_bp.route("/compras/nueva", methods=["GET", "POST"])
@login_required
def nueva_compra():
    _require(PERMISO)
    insumos = ParqInsumo.query.filter_by(activo=True).order_by(ParqInsumo.nombre).all()
    if request.method == "POST":
        f = request.form
        fecha = _fecha(f.get("fecha")) or date.today()
        proveedor = (f.get("proveedor") or "").strip()[:150] or None
        obs = (f.get("observaciones") or "").strip()[:300] or None
        filas, afectados = [], {}
        for i_, c_, v_, p_ in zip(f.getlist("c_insumo"), f.getlist("c_cant"), f.getlist("c_total"),
                                  f.getlist("c_precio")):
            if not str(i_).isdigit():
                if _num(c_) or _num(v_):
                    flash("Elige el insumo en cada renglón de la compra.", "danger")
                    return render_template("parqueadero/compra_form.html", insumos=insumos, hoy=date.today(),
                                           preseleccion=None, cop=_cop, nav_tipo="inventario")
                continue
            ins = db.session.get(ParqInsumo, int(i_))
            cant, total = _num(c_), _num(v_)
            if not ins:
                continue
            if cant <= 0:
                flash(f"La cantidad de «{ins.nombre}» debe ser mayor a cero.", "danger")
                return render_template("parqueadero/compra_form.html", insumos=insumos, hoy=date.today(),
                                       preseleccion=None, cop=_cop, nav_tipo="inventario")
            if total < 0:
                flash("El valor no puede ser negativo.", "danger")
                return render_template("parqueadero/compra_form.html", insumos=insumos, hoy=date.today(),
                                       preseleccion=None, cop=_cop, nav_tipo="inventario")
            filas.append((ins, cant, total, _num(p_)))
        if not filas:
            flash("Agrega al menos un insumo comprado.", "danger")
            return redirect(url_for("parq_inventario.nueva_compra"))
        for ins, cant, total, precio in filas:
            db.session.add(ParqInsumoMov(
                insumo_id=ins.id, fecha=fecha, tipo="compra", cantidad=cant,
                costo_unitario=round(total / cant, 2), valor_total=round(total, 2),
                proveedor=proveedor, observaciones=obs, usuario=_usuario()))
            if precio > 0:
                ins.precio_venta = precio
            afectados[ins.id] = ins
        for ins in afectados.values():
            recalcular_insumo(ins)
        db.session.commit()
        flash(f"Compra registrada: {len(filas)} renglón(es) por {_cop(sum(t for _, _, t, _ in filas))}.",
              "success")
        if len(afectados) == 1:
            return redirect(url_for("parq_inventario.ver_insumo", iid=next(iter(afectados))))
        return redirect(url_for("parq_inventario.inventario"))
    pre = request.args.get("insumo", type=int)
    return render_template("parqueadero/compra_form.html", insumos=insumos, hoy=date.today(),
                           preseleccion=pre, cop=_cop, nav_tipo="inventario")


# ── EXPORTAR ─────────────────────────────────────────────────────────────────

@parq_inv_bp.route("/exportar")
@login_required
def exportar_inventario():
    _require(PERMISO)
    rango = _rango_param()
    insumos = ParqInsumo.query.order_by(ParqInsumo.area, ParqInsumo.nombre).all()
    filas = [{
        "Insumo": i.nombre, "Área": i.area_label, "Categoría": i.categoria, "Unidad": i.unidad,
        "Tipo": "Descontable" if i.descontable else "Consumo libre",
        "Stock": _f(i.stock), "Stock mínimo": _f(i.stock_minimo),
        "Costo promedio": _f(i.costo_promedio), "Precio venta": _f(i.precio_venta),
        "Ganancia por unidad": i.ganancia_unitaria, "Margen % (sobre venta)": i.margen,
        "% sobre costo": i.markup, "Valor en stock": i.valor_stock, "Activo": "Sí" if i.activo else "No",
    } for i in insumos]
    movs = ParqInsumoMov.query.filter(ParqInsumoMov.fecha >= rango["ini"], ParqInsumoMov.fecha <= rango["fin"])\
        .order_by(ParqInsumoMov.fecha, ParqInsumoMov.id).all()
    kardex = [{
        "Fecha": m.fecha, "Insumo": m.insumo.nombre, "Movimiento": m.tipo_label, "Cantidad": _f(m.cantidad),
        "Costo unitario": _f(m.costo_unitario), "Valor": _f(m.valor_total), "Saldo": _f(m.stock_despues),
        "Proveedor": m.proveedor, "Servicio": f"{m.servicio.tipo_label} {m.servicio.placa}" if m.servicio else "",
        "Observaciones": m.observaciones, "Usuario": m.usuario,
    } for m in movs]
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame(filas or [{"Insumo": "Sin insumos"}]).to_excel(xw, sheet_name="Inventario", index=False)
        pd.DataFrame(kardex or [{"Fecha": "Sin movimientos"}]).to_excel(xw, sheet_name="Movimientos", index=False)
    buf.seek(0)
    return send_file(buf, as_attachment=True,
                     download_name=f"Inventario_{date.today().isoformat()}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
