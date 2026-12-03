"""
Módulo Control de Excesos de Velocidad.
- NEO reporta excesos.
- Coordinadores registran la acción tomada.
"""
from datetime import datetime, date

from flask import (Blueprint, render_template, request, redirect,
                   url_for, flash, jsonify, abort)
from flask_login import login_required, current_user
from sqlalchemy import func

from app.extensions import db
from app.models.exceso_velocidad import ExcesoVelocidad

excesos_bp = Blueprint("excesos", __name__, url_prefix="/excesos")


def _require(permiso):
    if not current_user.tiene_permiso(permiso):
        abort(403)


# ── Lista principal ────────────────────────────────────────────────────────────

@excesos_bp.route("/")
@login_required
def lista():
    _require("excesos.ver")

    # Filtros
    sede      = request.args.get("sede", "").strip()
    contrato  = request.args.get("contrato", "").strip()
    vehiculo  = request.args.get("vehiculo", "").strip()
    conductor = request.args.get("conductor", "").strip()
    estado    = request.args.get("estado", "")     # "" | "sin_accion" | "con_accion"
    fecha_ini = request.args.get("fecha_ini", "")
    fecha_fin = request.args.get("fecha_fin", "")
    page      = request.args.get("page", 1, type=int)

    q = ExcesoVelocidad.query.filter_by(eliminado=False)

    if sede:
        q = q.filter(ExcesoVelocidad.sede.ilike(f"%{sede}%"))
    if contrato:
        q = q.filter(ExcesoVelocidad.contrato.ilike(f"%{contrato}%"))
    if vehiculo:
        q = q.filter(ExcesoVelocidad.vehiculo.ilike(f"%{vehiculo}%"))
    if conductor:
        q = q.filter(ExcesoVelocidad.nombre_conductor.ilike(f"%{conductor}%"))
    if estado == "sin_accion":
        q = q.filter(ExcesoVelocidad.accion_tomada.is_(None))
    elif estado == "con_accion":
        q = q.filter(ExcesoVelocidad.accion_tomada.isnot(None))
    if fecha_ini:
        try:
            q = q.filter(ExcesoVelocidad.fecha >= datetime.strptime(fecha_ini, "%Y-%m-%d").date())
        except ValueError:
            pass
    if fecha_fin:
        try:
            q = q.filter(ExcesoVelocidad.fecha <= datetime.strptime(fecha_fin, "%Y-%m-%d").date())
        except ValueError:
            pass

    q = q.order_by(ExcesoVelocidad.fecha.desc(), ExcesoVelocidad.hora_inicio.desc())
    paginado = q.paginate(page=page, per_page=50, error_out=False)

    # KPIs rápidos
    total_sin  = ExcesoVelocidad.query.filter_by(eliminado=False, accion_tomada=None).count()
    total_hoy  = ExcesoVelocidad.query.filter(
        ExcesoVelocidad.eliminado == False,
        ExcesoVelocidad.fecha == date.today()
    ).count()

    # Opciones únicas para filtros
    sedes     = [r[0] for r in db.session.query(ExcesoVelocidad.sede).distinct().order_by(ExcesoVelocidad.sede).all()]
    contratos = [r[0] for r in db.session.query(ExcesoVelocidad.contrato).distinct().order_by(ExcesoVelocidad.contrato).all()]

    return render_template("excesos/lista.html",
        excesos=paginado,
        total_sin=total_sin,
        total_hoy=total_hoy,
        sedes=sedes,
        contratos=contratos,
        filtros=dict(sede=sede, contrato=contrato, vehiculo=vehiculo,
                     conductor=conductor, estado=estado,
                     fecha_ini=fecha_ini, fecha_fin=fecha_fin),
    )


# ── Nuevo exceso (NEO) ─────────────────────────────────────────────────────────

@excesos_bp.route("/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    _require("excesos.reportar")

    if request.method == "POST":
        def _dt(campo):
            v = request.form.get(campo, "").strip()
            for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    return datetime.strptime(v, fmt)
                except (ValueError, AttributeError):
                    pass
            return None

        def _fecha(campo):
            v = request.form.get(campo, "").strip()
            try:
                return datetime.strptime(v, "%Y-%m-%d").date()
            except (ValueError, AttributeError):
                return None

        exc = ExcesoVelocidad(
            sede             = request.form.get("sede", "").strip(),
            contrato         = request.form.get("contrato", "").strip(),
            proceso          = request.form.get("proceso", "").strip(),
            vehiculo         = request.form.get("vehiculo", "").strip().upper(),
            fecha            = _fecha("fecha") or date.today(),
            hora_inicio      = _dt("hora_inicio"),
            hora_fin         = _dt("hora_fin"),
            duracion         = request.form.get("duracion", "").strip(),
            velocidad_max    = request.form.get("velocidad_max", type=int),
            posicion         = request.form.get("posicion", "").strip(),
            nombre_conductor = request.form.get("nombre_conductor", "").strip(),
            tipo_vehiculo    = request.form.get("tipo_vehiculo", "").strip(),
            accion_sugerida  = request.form.get("accion_sugerida", "").strip() or None,
            envio_evidencia  = request.form.get("envio_evidencia", "").strip() or None,
            obs              = request.form.get("obs", "").strip() or None,
            accion_tomada    = request.form.get("accion_tomada", "").strip() or None,
            creado_por       = current_user.nombre,
        )
        db.session.add(exc)
        db.session.commit()
        flash("Exceso de velocidad registrado.", "success")
        return redirect(url_for("excesos.lista"))

    return render_template("excesos/nuevo.html")


# ── Detalle + acción del coordinador ──────────────────────────────────────────

@excesos_bp.route("/<int:id>")
@login_required
def detalle(id):
    _require("excesos.ver")
    exc = ExcesoVelocidad.query.filter_by(id=id, eliminado=False).first_or_404()
    return render_template("excesos/detalle.html", exc=exc)


@excesos_bp.route("/<int:id>/accion", methods=["POST"])
@login_required
def guardar_accion(id):
    _require("excesos.accion")
    exc = ExcesoVelocidad.query.filter_by(id=id, eliminado=False).first_or_404()
    accion = request.form.get("accion_tomada", "").strip()
    if not accion:
        flash("La acción tomada no puede estar vacía.", "warning")
        return redirect(url_for("excesos.detalle", id=id))
    exc.accion_tomada = accion
    exc.atendido_por  = current_user.nombre
    exc.atendido_en   = datetime.now()
    db.session.commit()
    flash("Acción registrada.", "success")
    return redirect(url_for("excesos.lista"))


# ── Eliminar (soft delete) ─────────────────────────────────────────────────────

@excesos_bp.route("/<int:id>/eliminar", methods=["POST"])
@login_required
def eliminar(id):
    _require("excesos.eliminar")
    exc = ExcesoVelocidad.query.filter_by(id=id, eliminado=False).first_or_404()
    exc.eliminado = True
    db.session.commit()
    return jsonify(ok=True)


# ── API: pendientes (para badge en menú) ──────────────────────────────────────

@excesos_bp.route("/api/pendientes")
@login_required
def api_pendientes():
    n = ExcesoVelocidad.query.filter_by(eliminado=False, accion_tomada=None).count()
    return jsonify(pendientes=n)
