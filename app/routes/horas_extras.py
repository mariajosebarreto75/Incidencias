import os
import uuid
from datetime import datetime, date
from functools import wraps
from flask import Blueprint, render_template, request, jsonify, abort, current_app
from flask_login import login_required, current_user

import json

from app.extensions import db
from app.models.hora_extra import (
    HoraExtra, CONCEPTOS_HE, FACTOR_HE,
    ESTADO_PEND_DIRECTOR, ESTADO_RECH_DIRECTOR, ESTADOS_DIRECTOR,
)
from app.models.he_jerarquia import HeJerarquia
from app.models.user import User
from app.models.he_concepto import HeConcepto
from app.models.contrato import Contrato
from app.models.persona import Persona
from app.models.user_contrato import UserContrato
from app.models.supervisor import Supervisor
from app.models.he_corte import HeCorte
from app.models.he_config import HeConfig
from app.models.he_audit_log import HeAuditLog

he_bp = Blueprint("he_bp", __name__)


def _audit(operacion, registro, estado_antes=None, estado_desp=None, datos_antes=None, datos_desp=None):
    """Registra una operación en el log de auditoría."""
    try:
        ip = request.remote_addr if request else None
        db.session.add(
            HeAuditLog(
                operacion    = operacion,
                registro_id  = registro.id if registro else None,
                contrato_id  = registro.contrato_id if registro else None,
                contrato_nom = registro.contrato.contrato if (registro and registro.contrato) else None,
                fecha_labor  = registro.fecha_labor if registro else None,
                cedula       = registro.cedula if registro else None,
                nombre       = registro.nombre if registro else None,
                horas_rep    = registro.horas_reportadas if registro else None,
                id_concepto  = registro.id_concepto if registro else None,
                tipo_he      = registro.tipo_he if registro else None,
                estado_antes = estado_antes,
                estado_desp  = estado_desp,
                datos_antes  = json.dumps(datos_antes, default=str) if datos_antes else None,
                datos_desp   = json.dumps(datos_desp, default=str) if datos_desp else None,
                usuario_id   = current_user.id if current_user else None,
                usuario_nom  = current_user.nombre_completo if current_user else None,
                usuario_rol  = current_user.rol if current_user else None,
                ip           = ip,
                fecha        = datetime.now(),
            )
        )
    except Exception:
        pass  # auditoría nunca debe interrumpir la operación principal


MODULOS = {
    "horas_extras": "Horas Extras",
}


def _es_admin_general(nombre_contrato):
    """True si el contrato es del área administrativa: todo nombre que contenga "Administración"
    (ignora tildes y mayúsculas), ej. "Administración General" o "Administración - Financiera".
    En estos contratos quien reporta es quien autoriza, Justificación/Observación son obligatorias
    y lo que reporta un coordinador pasa por su director antes de NEO."""
    import unicodedata
    s = unicodedata.normalize("NFKD", str(nombre_contrato or "")).encode("ascii", "ignore").decode().lower()
    return "administracion" in s


# Roles cuyos reportes en Administración General NO pasan por aprobación del director
_ROLES_SIN_APROB_DIRECTOR = ("neo", "admin", "director")


def _requiere_aprob_director(nombre_contrato, usuario=None):
    """True si lo que reporta `usuario` en este contrato debe aprobarlo su director antes de ir a NEO."""
    usuario = usuario or current_user
    return _es_admin_general(nombre_contrato) and usuario.rol.lower() not in _ROLES_SIN_APROB_DIRECTOR


def _director_de(user_id):
    j = HeJerarquia.query.filter_by(coordinador_id=user_id).first()
    return j.director_id if j else None


def _query_pend_director(director):
    """Registros pendientes de aprobación que le corresponden a `director` (admin: todos)."""
    q = HoraExtra.query.filter(HoraExtra.estado == ESTADO_PEND_DIRECTOR)
    if director.rol.lower() != "admin":
        coord_ids = [j.coordinador_id for j in HeJerarquia.query.filter_by(director_id=director.id).all()]
        q = q.filter(HoraExtra.reportado_por_id.in_(coord_ids or [-1]))
    return q


def contar_pend_director(director):
    return _query_pend_director(director).count()


def _reenviar_a_director(reg):
    """Si un coordinador edita un registro que aún no valida NEO, vuelve a requerir aprobación del director."""
    if not _requiere_aprob_director(reg.contrato.contrato if reg.contrato else ""):
        return
    if reg.estado in ("PENDIENTE", None) + ESTADOS_DIRECTOR:
        reg.estado               = ESTADO_PEND_DIRECTOR
        reg.aprobado_director_id = None
        reg.fecha_aprob_director = None


def permiso_requerido(permiso):
    def decorator(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if not current_user.tiene_permiso(permiso):
                abort(403)
            return f(*args, **kwargs)
        return wrapper
    return decorator


def _contratos_del_usuario():
    rol = current_user.rol.lower()
    if rol in ("admin", "neo"):
        return Contrato.query.filter_by(activo=True).order_by(Contrato.contrato).all()
    nombres = [uc.contrato for uc in UserContrato.query.filter_by(user_id=current_user.id).all()]
    if nombres:
        return Contrato.query.filter(Contrato.contrato.in_(nombres), Contrato.activo == True).order_by(Contrato.contrato).all()
    # Coordinadores/supervisores/directores sin contratos asignados explícitamente → ven todos
    if rol in ("coordinador", "director", "supervisor", "analista"):
        return Contrato.query.filter_by(activo=True).order_by(Contrato.contrato).all()
    return []


def _ids_contratos_usuario():
    """Devuelve set de contrato_id permitidos para el usuario actual."""
    nombres = [uc.contrato for uc in UserContrato.query.filter_by(user_id=current_user.id).all()]
    if nombres:
        return {c.id for c in Contrato.query.filter(Contrato.contrato.in_(nombres)).all()}
    # Sin contratos asignados → todos (para coordinador/director/supervisor sin asignación explícita)
    if current_user.rol.lower() in ("coordinador", "director", "supervisor", "admin", "neo"):
        return {c.id for c in Contrato.query.filter_by(activo=True).all()}
    return set()


# ── API: supervisores por contrato ───────────────────────────────────────────
@he_bp.route("/api/he/supervisores")
@login_required
def api_he_supervisores():
    from app.models.supervisor import supervisor_contrato
    contrato_id = request.args.get("contrato_id", type=int)
    todos = Supervisor.query.filter_by(activo=True).order_by(Supervisor.nombre).all()
    if not contrato_id:
        return jsonify([s.nombre for s in todos])
    # IDs con al menos un contrato asignado
    con_contrato_ids = {
        row[0] for row in db.session.query(supervisor_contrato.c.supervisor_id).all()
    }
    # IDs asignados específicamente a este contrato
    asignados_ids = {
        row[0] for row in db.session.query(supervisor_contrato.c.supervisor_id)
        .filter(supervisor_contrato.c.contrato_id == contrato_id).all()
    }
    resultado = [
        s.nombre for s in todos
        if s.id in asignados_ids or s.id not in con_contrato_ids
    ]
    return jsonify(resultado)


# ── API: orden de columnas de las grillas (preferencia de cada usuario) ──────
_GRILLAS_HE = {"registro": "he_registro_cols"}


@he_bp.route("/api/he/columnas/<grilla>", methods=["GET", "PUT"])
@login_required
def api_he_columnas(grilla):
    from app.models.user_ui_pref import UserUiPref
    clave = _GRILLAS_HE.get(grilla)
    if not clave:
        abort(404)
    pref = UserUiPref.query.filter_by(user_id=current_user.id, clave=clave).first()
    if request.method == "GET":
        return jsonify({"orden": json.loads(pref.valor) if pref else None})

    orden = (request.get_json(silent=True) or {}).get("orden")
    if orden is not None:
        if not (isinstance(orden, list) and all(isinstance(i, int) for i in orden)
                and sorted(orden) == list(range(len(orden)))):
            return jsonify({"ok": False, "msg": "Orden de columnas inválido"}), 400
    if orden is None:
        if pref:
            db.session.delete(pref)
    elif pref:
        pref.valor = json.dumps(orden)
    else:
        db.session.add(UserUiPref(user_id=current_user.id, clave=clave, valor=json.dumps(orden)))
    db.session.commit()
    return jsonify({"ok": True})


# ── API: buscar persona por cédula ────────────────────────────────────────────
@he_bp.route("/api/he/persona")
@login_required
def api_persona_he():
    cedula = request.args.get("cedula", "").strip()
    if not cedula:
        return jsonify({"ok": False})
    p = Persona.query.filter_by(Documento=cedula).first()
    if not p:
        return jsonify({"ok": False})
    return jsonify({"ok": True, "nombre": p.Nombre, "salario": p.Salario})


# ── API: resolver nombres por cédulas (batch) ─────────────────────────────────
@he_bp.route("/api/he/personas/nombres", methods=["POST"])
@login_required
def api_personas_nombres():
    cedulas = request.json or []
    if not cedulas:
        return jsonify({})
    personas = Persona.query.filter(Persona.Documento.in_(cedulas)).all()
    return jsonify({p.Documento: p.Nombre for p in personas})


# ── API: listar registros (coordinador: solo los suyos; NEO: todos) ────────────
@he_bp.route("/api/he/registros")
@login_required
def api_he_registros():
    q = HoraExtra.query
    rol = current_user.rol.lower()
    if rol in ("coordinador", "director", "supervisor", "analista") or \
       (rol not in ("admin", "neo") and current_user.tiene_permiso("horas_extras")):
        ids = _ids_contratos_usuario()
        q = q.filter(HoraExtra.contrato_id.in_(ids))

    # NEO no ve lo que aún no aprobó el director (o que el director rechazó)
    if rol == "neo" or request.args.get("vista") == "neo":
        q = q.filter(db.or_(HoraExtra.estado.is_(None), HoraExtra.estado.notin_(ESTADOS_DIRECTOR)))

    contrato_id  = request.args.get("contrato_id", type=int)
    mes          = request.args.get("mes", "")
    estado       = request.args.get("estado", "")
    corte_id     = request.args.get("corte_id", type=int)
    fecha_desde  = request.args.get("fecha_desde", "")
    fecha_hasta  = request.args.get("fecha_hasta", "")
    id_concepto  = request.args.get("id_concepto", "")

    if contrato_id:
        q = q.filter(HoraExtra.contrato_id == contrato_id)

    if corte_id:
        corte_obj = db.session.get(HeCorte, corte_id)
        if corte_obj:
            from sqlalchemy import or_ as sa_or
            q = q.filter(sa_or(
                HoraExtra.corte_id == corte_id,
                db.and_(
                    HoraExtra.fecha_labor >= corte_obj.fecha_inicio,
                    HoraExtra.fecha_labor <= corte_obj.fecha_fin,
                )
            ))
        else:
            q = q.filter(HoraExtra.corte_id == corte_id)

    if fecha_desde and not corte_id:
        try:
            q = q.filter(HoraExtra.fecha_labor >= date.fromisoformat(fecha_desde))
        except Exception:
            pass
    if fecha_hasta and not corte_id:
        try:
            q = q.filter(HoraExtra.fecha_labor <= date.fromisoformat(fecha_hasta))
        except Exception:
            pass
    if mes and not fecha_desde and not fecha_hasta and not corte_id:
        try:
            year, month = mes.split("-")
            q = q.filter(
                db.extract("year",  HoraExtra.fecha_labor) == int(year),
                db.extract("month", HoraExtra.fecha_labor) == int(month),
            )
        except Exception:
            pass
    if estado:
        q = q.filter(HoraExtra.estado == estado)
    if id_concepto:
        q = q.filter(HoraExtra.id_concepto == id_concepto)

    try:
        registros = q.order_by(HoraExtra.fecha_reporte.desc()).all()
        return jsonify([r.to_dict() for r in registros])
    except Exception as e:
        import traceback
        return jsonify({"error": str(e), "trace": traceback.format_exc()}), 500


# ── DASHBOARD HE ─────────────────────────────────────────────────────────────
@he_bp.route("/he/dashboard")
@login_required
def he_dashboard():
    rol = current_user.rol.lower()
    if not (rol in ("admin", "gerente") or current_user.tiene_permiso("dashboard_he")):
        abort(403)
    contratos = _contratos_del_usuario() if rol == "admin" else _contratos_del_usuario()
    # Deduplicar por rango de fechas: un solo corte por período (preferir contrato_id no nulo)
    _todos_cortes = HeCorte.query.order_by(HeCorte.fecha_inicio.desc(), HeCorte.contrato_id.desc()).all()
    _vistos = set()
    cortes = []
    for _c in _todos_cortes:
        _key = (_c.fecha_inicio, _c.fecha_fin)
        if _key not in _vistos:
            _vistos.add(_key)
            cortes.append(_c)
    home_por_rol = {
        "neo":         "neo.home_neo",
        "coordinador": "coordinador.dashboard_coordinador",
        "admin":       "admin_bp.dashboard",
        "director":    "dashboard.director",
        "gerente":     "dashboard.dashboards_hub",
    }
    puede_aprobar_director = _puede_aprobar_director()
    return render_template("horas_extras/dashboard_he.html",
                           contratos=contratos, cortes=cortes,
                           home_endpoint=home_por_rol.get(rol),
                           puede_aprobar_director=puede_aprobar_director)


# ── HUB: página de selección de módulo ───────────────────────────────────────
@he_bp.route("/horas-extras")
@login_required
def he_hub():
    rol = current_user.rol.lower()
    # NEO nunca ingresa horas (solo valida); coordinador/supervisor/director nunca validan
    puede_ingresar = rol != "neo" and (
        rol in ("coordinador", "director", "supervisor", "admin", "analista")
        or current_user.tiene_permiso("horas_extras")
    )
    puede_validar  = rol in ("neo", "admin")
    if rol in ("coordinador", "director", "supervisor", "analista"):
        base_template = "coordinador/navbarcoor.html"
    elif rol == "neo":
        base_template = "neo/navbNeo.html"
    else:
        base_template = "coordinador/navbarcoor.html"
    contratos = _contratos_del_usuario() if puede_ingresar else []
    puede_aprobar_director = rol in ("director", "admin")
    return render_template(
        "horas_extras/hub.html",
        base_template=base_template,
        puede_ingresar=puede_ingresar,
        puede_validar=puede_validar,
        puede_aprobar_director=puede_aprobar_director,
        pend_director=contar_pend_director(current_user) if puede_aprobar_director else 0,
        contratos=contratos,
        title="Horas Extras",
    )


# ── COORDINADOR: página de registro ──────────────────────────────────────────
@he_bp.route("/coordinador/horas-extras")
@login_required
def he_coordinador():
    rol = current_user.rol.lower()
    if rol == "neo" or (
        rol not in ("admin", "coordinador", "director", "supervisor", "analista")
        and not current_user.tiene_permiso("horas_extras")
    ):
        abort(403)
    contratos = _contratos_del_usuario()
    puede_aprobar = rol in ("director", "admin")
    return render_template(
        "coordinador/horas_extras.html",
        contratos=contratos,
        conceptos=CONCEPTOS_HE,
        title="Horas Extras",
        puede_aprobar_director=puede_aprobar,
        pend_director=contar_pend_director(current_user) if puede_aprobar else 0,
    )


# ── API: guardar uno o varios registros (POST) ────────────────────────────────
@he_bp.route("/api/he/guardar", methods=["POST"])
@login_required
def api_he_guardar():
    data = request.get_json(silent=True) or {}
    filas = data.get("filas", [])
    if not filas:
        return jsonify({"ok": False, "msg": "Sin filas"}), 400

    rol = current_user.rol.lower()
    puede_guardar = (
        rol in ("admin", "neo", "coordinador", "director", "supervisor", "analista")
        or current_user.tiene_permiso("horas_extras")
    )
    if not puede_guardar:
        return jsonify({"ok": False, "msg": "Sin permiso para registrar horas extras"}), 403

    # Roles que tienen vista restringida de contratos (no ven todos)
    ids_permitidos = _ids_contratos_usuario() if rol in ("coordinador", "director", "supervisor", "analista") else None
    # Usuarios con permiso explícito también restringidos a sus contratos asignados
    if ids_permitidos is None and rol not in ("admin", "neo") and current_user.tiene_permiso("horas_extras"):
        ids_permitidos = _ids_contratos_usuario()

    # Pre-cargar contratos y cortes en memoria (evita N+1 queries)
    _contratos_lista = Contrato.query.all()
    todos_contratos  = {c.contrato.strip().lower(): c.id for c in _contratos_lista}
    contratos_nombre = {c.id: c.contrato for c in _contratos_lista}
    todos_cortes     = HeCorte.query.all()
    ahora            = datetime.now()
    uid              = current_user.id

    def _cid(f):
        v = f.get("contrato_id")
        if v:
            return int(v)
        nombre = str(f.get("contrato") or "").strip().lower()
        # 1) Coincidencia exacta
        cid = todos_contratos.get(nombre)
        if cid:
            return cid
        # 2) Búsqueda parcial: el nombre del Excel está contenido en el nombre de la BD
        #    o viceversa (ej. "MTTO CHAPARRAL" ↔ "Tolima Mantenimiento (014) - MTTO - Chaparral")
        for bd_nombre, bd_id in todos_contratos.items():
            if nombre in bd_nombre or bd_nombre in nombre:
                return bd_id
        return None

    def _corte(cid, fl):
        if not fl:
            return None
        for c in todos_cortes:
            if c.fecha_inicio <= fl <= c.fecha_fin and c.contrato_id == cid:
                return c.id
        for c in todos_cortes:
            if c.fecha_inicio <= fl <= c.fecha_fin and c.contrato_id is None:
                return c.id
        return None

    def _num(v):
        try:
            return float(v) if v not in (None, "", "0", 0) else None
        except Exception:
            return None

    import re as _re
    def _hora(v):
        """Extrae HH:MM de cualquier formato que llegue (string 'HH:MM', datetime de Handsontable, etc.)"""
        if not v:
            return ""
        s = str(v).strip()
        # Ya es HH:MM o HH:MM:SS
        m = _re.search(r'\b(\d{1,2}):(\d{2})', s)
        if m:
            return f"{int(m.group(1)):02d}:{m.group(2)}"
        return s[:20]  # fallback: truncar a 20 chars

    registros = []
    omitidos  = 0
    contratos_no_encontrados = {}   # nombre -> lista de filas
    for f in filas:
        cid = _cid(f)
        if not cid:
            nombre_contrato = str(f.get("contrato") or "").strip() or "(sin contrato)"
            if nombre_contrato not in contratos_no_encontrados:
                contratos_no_encontrados[nombre_contrato] = []
            contratos_no_encontrados[nombre_contrato].append(len(registros) + omitidos + 1)
            omitidos += 1
            continue
        if ids_permitidos is not None and cid not in ids_permitidos:
            return jsonify({"ok": False, "msg": "Contrato no asignado a su usuario"}), 403

        # Administración General: autoriza quien reporta
        admin_general = _es_admin_general(contratos_nombre.get(cid))
        if admin_general:
            f["autorizacion_sup"] = current_user.nombre_completo
        # ...y si reporta un coordinador, antes de NEO debe aprobar su director
        aprob_director = _requiere_aprob_director(contratos_nombre.get(cid))
        if aprob_director and not _director_de(uid):
            return jsonify({
                "ok": False,
                "msg": "No tiene un director asignado para aprobar sus horas extras de Administración General. "
                       "Solicite al administrador que se lo asigne en Usuarios → Permisos."
            }), 422

        # Validar campos obligatorios
        fila_num = len(registros) + omitidos + 1
        faltantes_be = []
        if not str(f.get("cedula") or "").strip():            faltantes_be.append("Cédula")
        if not str(f.get("recurso") or "").strip():           faltantes_be.append("Recurso")
        if not str(f.get("placa") or "").strip():             faltantes_be.append("Placa")
        if not str(f.get("hora_inicio") or "").strip():       faltantes_be.append("Hora Inicio")
        if not str(f.get("hora_fin") or "").strip():          faltantes_be.append("Hora Fin")
        if not str(f.get("id_concepto") or "").strip():       faltantes_be.append("Id Concepto")
        if not str(f.get("autorizacion_sup") or "").strip():  faltantes_be.append("Autorización Supervisor")
        if not str(f.get("justificacion") or "").strip():     faltantes_be.append("Motivo Hora Extra")
        if admin_general and not str(f.get("observacion") or "").strip():
            faltantes_be.append("Observación")
        hrs_rep_val = round(float(f.get("horas_reportadas") or 0), 2)
        hrs_comp_val = round(float(f.get("horas_compensadas") or 0), 2)
        # Permitir 0 reportadas solo si hay horas compensadas (registro que se compensó)
        if hrs_rep_val <= 0 and hrs_comp_val <= 0:            faltantes_be.append("#Hrs Reportadas")
        if not f.get("fecha_labor"):                          faltantes_be.append("Fecha Labor")
        if faltantes_be:
            return jsonify({
                "ok": False,
                "msg": f"Fila {fila_num}: campos obligatorios vacíos: {', '.join(faltantes_be)}"
            }), 422

        try:
            fl = date.fromisoformat(str(f["fecha_labor"])) if f.get("fecha_labor") else date.today()
        except Exception:
            fl = date.today()

        # Rechazar si la fecha cae en un corte CERRADO
        for corte_c in todos_cortes:
            if (corte_c.estado == "CERRADO"
                    and corte_c.fecha_inicio <= fl <= corte_c.fecha_fin
                    and (corte_c.contrato_id == cid or corte_c.contrato_id is None)):
                return jsonify({
                    "ok": False,
                    "msg": f"El corte '{corte_c.nombre}' está CERRADO. No se pueden agregar horas para fechas del {corte_c.fecha_inicio} al {corte_c.fecha_fin}."
                }), 422

        concepto = str(f.get("id_concepto") or "").strip().zfill(2) if str(f.get("id_concepto") or "").strip() else ""
        tipo_he  = str(f.get("tipo_he") or CONCEPTOS_HE.get(concepto, "")).strip()
        auth_neo = str(f.get("autorizacion_neo") or "").strip().upper()
        hrs_auth = f.get("horas_autorizadas")
        estado   = auth_neo if auth_neo in ("CONFORME", "NO CONFORME", "DESCONTADA") else "PENDIENTE"
        if aprob_director:
            estado, auth_neo, hrs_auth = ESTADO_PEND_DIRECTOR, None, None
        if estado in ("PENDIENTE", ESTADO_PEND_DIRECTOR):
            auth_neo = None

        registros.append({
            "contrato_id":       cid,
            "fecha_labor":       fl,
            "cedula":            str(f.get("cedula")  or "").strip(),
            "nombre":            str(f.get("nombre")  or "").strip(),
            "recurso":           str(f.get("recurso") or "").strip(),
            "id_concepto":       concepto,
            "tipo_he":           tipo_he,
            "horas_reportadas":  round(float(f.get("horas_reportadas")  or 0), 2),
            "horas_compensadas": round(float(f.get("horas_compensadas") or 0), 2),
            "placa":             str(f.get("placa")       or "").strip(),
            "hora_inicio":       _hora(f.get("hora_inicio")),
            "hora_fin":          _hora(f.get("hora_fin")),
            "autorizacion_sup":  str(f.get("autorizacion_sup") or "").strip(),
            "justificacion":     str(f.get("justificacion")    or "").strip(),
            "observacion":       str(f.get("observacion")      or "").strip(),
            "valor_extra_nomina":_num(f.get("valor_extra_nomina")),
            "valor_extra":       _num(f.get("valor_extra")),
            "autorizacion_neo":  auth_neo,
            "horas_autorizadas": round(float(hrs_auth), 2) if hrs_auth not in (None, "") else None,
            "obs_neo":           str(f.get("obs_neo") or "").strip(),
            "estado":            estado,
            "reportado_por_id":  uid,
            "fecha_reporte":     ahora,
            "corte_id":          _corte(cid, fl),
            # Si llega ya validado (CONFORME/NO CONFORME/DESCONTADA), registrar quién lo hizo
            "validado_por_id":   uid if estado in ("CONFORME", "NO CONFORME", "DESCONTADA") else None,
            "fecha_validacion":  ahora if estado in ("CONFORME", "NO CONFORME", "DESCONTADA") else None,
        })

    if contratos_no_encontrados:
        detalle = [
            {"contrato": nombre, "filas": filas_cnt[:5], "total": len(filas_cnt)}
            for nombre, filas_cnt in contratos_no_encontrados.items()
        ]
        return jsonify({
            "ok": False,
            "contratos_no_encontrados": True,
            "msg": f"{omitidos} fila(s) tienen contratos que no existen en el sistema. Corrija los nombres antes de importar.",
            "detalle": detalle,
        }), 422

    if not registros:
        return jsonify({"ok": False, "msg": "Sin registros válidos"}), 400

    # ── Validación de duplicados ──────────────────────────────────────────────
    # Clave: contrato + cédula + concepto (normalizado 2 dígitos) + fecha + horas
    from sqlalchemy import tuple_ as sa_tuple
    claves_bd = sa_tuple(
        HoraExtra.contrato_id, HoraExtra.cedula,
        HoraExtra.id_concepto, HoraExtra.fecha_labor, HoraExtra.horas_reportadas
    )
    # Normalizar concepto para comparar: "3" → "03"
    def _norm_concepto(v):
        return str(v or "").strip().zfill(2)

    buscar = [(r["contrato_id"], r["cedula"], _norm_concepto(r["id_concepto"]),
               r["fecha_labor"], r["horas_reportadas"]) for r in registros]
    existentes = HoraExtra.query.filter(claves_bd.in_(
        [(r["contrato_id"], r["cedula"], r["id_concepto"],
          r["fecha_labor"], r["horas_reportadas"]) for r in registros]
    )).all()
    existentes_set = {
        (e.contrato_id, e.cedula, _norm_concepto(e.id_concepto),
         str(e.fecha_labor), e.horas_reportadas)
        for e in existentes
    }

    # Mapa de existentes por clave sin horas (para detectar compensaciones)
    existentes_obj = {
        (e.contrato_id, e.cedula, _norm_concepto(e.id_concepto), str(e.fecha_labor)): e
        for e in existentes
    }

    # 2) Separar válidos de duplicados (intra-lote + BD)
    lote_keys = {}
    registros_ok = []
    actualizaciones_comp = []   # registros a actualizar como compensados
    duplicados = []
    for i, r in enumerate(registros):
        k_sin_hrs = (r["contrato_id"], r["cedula"], _norm_concepto(r["id_concepto"]), str(r["fecha_labor"]))
        k = k_sin_hrs + (r["horas_reportadas"],)

        # Caso especial: horas_reportadas=0 con compensadas → actualizar registro existente
        if r["horas_reportadas"] == 0 and r.get("horas_compensadas", 0) > 0:
            reg_existente = existentes_obj.get(k_sin_hrs)
            if reg_existente:
                actualizaciones_comp.append((reg_existente, r))
                continue
            # Si no existe aún, insertar igual (será nuevo compensado)

        if k in lote_keys:
            duplicados.append({
                "fila": i + 1, "contrato": contratos_nombre.get(r["contrato_id"], ""),
                "cedula": r["cedula"], "concepto": r["id_concepto"],
                "fecha": str(r["fecha_labor"]), "hrs": r["horas_reportadas"],
                "motivo": f"Duplicado de fila {lote_keys[k] + 1} en este lote",
            })
        elif k in existentes_set:
            duplicados.append({
                "fila": i + 1, "contrato": contratos_nombre.get(r["contrato_id"], ""),
                "cedula": r["cedula"], "concepto": r["id_concepto"],
                "fecha": str(r["fecha_labor"]), "hrs": r["horas_reportadas"],
                "motivo": "Ya existe en la base de datos",
            })
        else:
            lote_keys[k] = i
            registros_ok.append(r)

    _audit_pendientes = []  # acumular logs para commit separado
    try:
        # Actualizar registros compensados (0 reportadas → actualizar compensadas)
        for reg_obj, datos in actualizaciones_comp:
            _datos_antes = reg_obj.to_dict()
            reg_obj.horas_compensadas = round(float(datos.get("horas_compensadas") or 0), 2)
            reg_obj.horas_reportadas  = 0
            if datos.get("observacion"):
                reg_obj.observacion = str(datos["observacion"]).strip()
            _audit_pendientes.append(("UPDATE", reg_obj, reg_obj.estado, reg_obj.estado,
                                      _datos_antes, reg_obj.to_dict()))

        if registros_ok:
            db.session.execute(db.insert(HoraExtra), registros_ok)
            db.session.flush()
            nuevos = HoraExtra.query.filter(
                HoraExtra.reportado_por_id == current_user.id
            ).order_by(HoraExtra.id.desc()).limit(len(registros_ok)).all()
            for r in nuevos:
                _audit_pendientes.append(("INSERT", r, None, r.estado, None, r.to_dict()))

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        import traceback
        return jsonify({"ok": False, "msg": str(e), "trace": traceback.format_exc()}), 500

    # Commit de auditoría separado: nunca debe revertir la operación principal
    try:
        for op, reg, ea, ed, da, dd in _audit_pendientes:
            _audit(op, reg, estado_antes=ea, estado_desp=ed, datos_antes=da, datos_desp=dd)
        db.session.commit()
    except Exception:
        db.session.rollback()

    return jsonify({
        "ok": True,
        "guardados": len(registros_ok),
        "compensados_actualizados": len(actualizaciones_comp),
        "omitidos": omitidos,
        "duplicados_omitidos": len(duplicados),
        "detalle_duplicados": duplicados,
    })


# ── API: actualizar lote de registros existentes (coordinador modifica) ──────
@he_bp.route("/api/he/actualizar-lote", methods=["POST"])
@login_required
def api_he_actualizar_lote():
    data  = request.get_json(silent=True) or {}
    filas = data.get("filas", [])
    if not filas:
        return jsonify({"ok": False, "msg": "Sin filas"}), 400

    rol = current_user.rol.lower()
    # NEO no edita registros de coordinador
    puede_editar = rol != "neo" and (
        rol in ("admin", "coordinador", "director", "supervisor", "analista")
        or current_user.tiene_permiso("horas_extras")
    )
    if not puede_editar:
        return jsonify({"ok": False, "msg": "Sin permiso para editar horas extras"}), 403

    ids_permitidos = _ids_contratos_usuario() if rol in ("coordinador", "director", "supervisor", "analista") else None
    if ids_permitidos is None and rol not in ("admin", "neo") and current_user.tiene_permiso("horas_extras"):
        ids_permitidos = _ids_contratos_usuario()
    actualizados = 0

    for f in filas:
        rid = f.get("id")
        if not rid:
            continue
        reg = db.session.get(HoraExtra, rid)
        if not reg:
            continue
        if ids_permitidos is not None and reg.contrato_id not in ids_permitidos:
            return jsonify({"ok": False, "msg": "Contrato no asignado a su usuario"}), 403

        # Rechazar edición si el registro pertenece a un corte cerrado
        if reg.corte_id:
            corte_reg = db.session.get(HeCorte, reg.corte_id)
            if corte_reg and corte_reg.estado == "CERRADO":
                return jsonify({"ok": False, "msg": f"El corte '{corte_reg.nombre}' está CERRADO. No se pueden modificar sus registros."}), 422
        else:
            # Sin corte asignado: buscar si la fecha cae en un corte cerrado
            todos_cortes_v = HeCorte.query.filter_by(estado="CERRADO").all()
            for corte_c in todos_cortes_v:
                if corte_c.fecha_inicio <= reg.fecha_labor <= corte_c.fecha_fin and (corte_c.contrato_id == reg.contrato_id or corte_c.contrato_id is None):
                    return jsonify({"ok": False, "msg": f"El corte '{corte_c.nombre}' está CERRADO. No se pueden modificar sus registros."}), 422

        # Snapshot antes del cambio para auditoría
        _estado_antes = reg.estado
        _datos_antes  = reg.to_dict()

        # Aplicar cambios solo a los campos editables por el coordinador
        if f.get("fecha_labor"):
            try:
                reg.fecha_labor = date.fromisoformat(str(f["fecha_labor"]))
            except Exception:
                pass
        for campo, attr in [
            ("cedula",           "cedula"),
            ("nombre",           "nombre"),
            ("recurso",          "recurso"),
            ("placa",            "placa"),
            ("hora_inicio",      "hora_inicio"),
            ("hora_fin",         "hora_fin"),
            ("id_concepto",      "id_concepto"),
            ("autorizacion_sup", "autorizacion_sup"),
            ("justificacion",    "justificacion"),
            ("observacion",      "observacion"),
        ]:
            if campo in f:
                setattr(reg, attr, str(f[campo] or "").strip())
        for campo, attr in [
            ("horas_reportadas",  "horas_reportadas"),
            ("horas_compensadas", "horas_compensadas"),
        ]:
            if campo in f:
                try:
                    setattr(reg, attr, int(float(f[campo] or 0)))
                except Exception:
                    pass
        if _es_admin_general(reg.contrato.contrato if reg.contrato else ""):
            # La autorización es quien reportó: no se edita a mano
            reg.autorizacion_sup = (_datos_antes.get("autorizacion_sup") or "").strip() or current_user.nombre_completo
            if not (reg.justificacion or "").strip() or not (reg.observacion or "").strip():
                db.session.rollback()
                return jsonify({"ok": False, "msg": "Administración General: Justificación y Observación son obligatorias."}), 422
            _reenviar_a_director(reg)
        concepto = getattr(reg, "id_concepto", "")
        if concepto:
            reg.tipo_he = CONCEPTOS_HE.get(str(concepto).strip().zfill(2), reg.tipo_he or "")
        _audit("UPDATE", reg, estado_antes=_estado_antes, estado_desp=reg.estado,
               datos_antes=_datos_antes, datos_desp=reg.to_dict())
        actualizados += 1

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500

    return jsonify({"ok": True, "actualizados": actualizados})


# ── API: obtener un registro por id ──────────────────────────────────────────
@he_bp.route("/api/he/<int:id>", methods=["GET"])
@login_required
def api_he_get(id):
    try:
        he = HoraExtra.query.get_or_404(id)
        if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
            if he.contrato_id not in _ids_contratos_usuario():
                return jsonify({"ok": False, "msg": "No autorizado"}), 403
        return jsonify({"ok": True, "registro": he.to_dict()})
    except Exception as e:
        import traceback
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


# ── API: actualizar registro (coordinador puede editar PENDIENTE) ─────────────
@he_bp.route("/api/he/<int:id>", methods=["PUT"])
@login_required
def api_he_actualizar(id):
    import traceback as _tb
    try:
        he = HoraExtra.query.get_or_404(id)
        f = request.get_json(silent=True) or {}
        if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
            if he.contrato_id not in _ids_contratos_usuario():
                return jsonify({"ok": False, "msg": "No autorizado"}), 403
            NEO_FIELDS = {"autorizacion_neo", "horas_autorizadas", "obs_neo", "estado"}
            if any(k in NEO_FIELDS for k in f):
                return jsonify({"ok": False, "msg": "No puede modificar campos de validación NEO"}), 403
            if "retroalimentacion" in f:
                if not he.autorizacion_neo:
                    return jsonify({"ok": False, "msg": "Solo puede retroalimentar registros ya validados por NEO"}), 403
                he.retroalimentacion = f["retroalimentacion"]
                he.retroalimentacion_por = current_user.nombre_completo if f["retroalimentacion"] else None
                db.session.commit()
                return jsonify({"ok": True})
        concepto = str(f.get("id_concepto") or he.id_concepto or "").strip()
        concepto = concepto.zfill(2) if concepto else concepto
        if f.get("fecha_labor"):
            fl = str(f["fecha_labor"]).strip()
            try:
                he.fecha_labor = date.fromisoformat(fl)          # YYYY-MM-DD
            except ValueError:
                he.fecha_labor = datetime.strptime(fl, "%d/%m/%Y").date()  # DD/MM/YYYY
        if "corte_id" in f:
            he.corte_id = int(f["corte_id"]) if f["corte_id"] else None
        he.cedula             = f.get("cedula", he.cedula)
        he.nombre             = f.get("nombre", he.nombre)
        he.recurso            = f.get("recurso", he.recurso)
        he.placa              = f.get("placa", he.placa)
        he.id_concepto        = concepto
        he.tipo_he            = CONCEPTOS_HE.get(concepto, he.tipo_he)
        he.horas_reportadas   = float(f.get("horas_reportadas") or he.horas_reportadas)
        he.horas_compensadas  = float(f.get("horas_compensadas") or 0)
        _auth_sup_antes       = he.autorizacion_sup
        he.autorizacion_sup   = f.get("autorizacion_sup", he.autorizacion_sup)
        he.justificacion      = f.get("justificacion", he.justificacion)
        he.observacion        = f.get("observacion", he.observacion)
        if _es_admin_general(he.contrato.contrato if he.contrato else ""):
            # La autorización es quien reportó: no se edita a mano
            he.autorizacion_sup = _auth_sup_antes
            if not (he.autorizacion_sup or "").strip():
                he.autorizacion_sup = current_user.nombre_completo
            if ("justificacion" in f or "observacion" in f) and (
                    not (he.justificacion or "").strip() or not (he.observacion or "").strip()):
                db.session.rollback()
                return jsonify({"ok": False, "msg": "Administración General: Justificación y Observación son obligatorias."}), 422
            _reenviar_a_director(he)
        if "retroalimentacion" in f:
            he.retroalimentacion = f["retroalimentacion"]
            he.retroalimentacion_por = current_user.nombre_completo if f["retroalimentacion"] else None
        if f.get("valor_hora")  is not None: he.valor_hora  = f["valor_hora"]
        if f.get("valor_extra") is not None: he.valor_extra = f["valor_extra"]
        val_nom = _calc_valor_nomina(he.cedula, he.id_concepto, he.horas_reportadas)
        if val_nom is not None:
            he.valor_extra_nomina = val_nom
        db.session.commit()
        return jsonify({
            "ok": True,
            "horas_reportadas":  float(he.horas_reportadas or 0),
            "horas_compensadas": float(he.horas_compensadas or 0),
        })
    except Exception as _e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(_e), "trace": _tb.format_exc()}), 500


# ── API: eliminar registro (coordinador solo PENDIENTE) ───────────────────────
@he_bp.route("/api/he/<int:id>", methods=["DELETE"])
@login_required
def api_he_eliminar(id):
    he = HoraExtra.query.get_or_404(id)
    if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
        if he.estado not in ("PENDIENTE",) + ESTADOS_DIRECTOR:
            return jsonify({"ok": False, "msg": "Solo se pueden eliminar registros pendientes"}), 403
        if he.contrato_id not in _ids_contratos_usuario():
            return jsonify({"ok": False, "msg": "No autorizado"}), 403
    elif current_user.rol.lower() in ("neo", "admin"):
        pass  # NEO y admin pueden eliminar cualquier registro
    _datos = he.to_dict()
    _estado = he.estado
    _cid = he.contrato_id
    _fl  = he.fecha_labor
    _ced = he.cedula
    _hrs = he.horas_reportadas
    _conc = he.id_concepto
    _tipo = he.tipo_he
    _nom  = he.nombre
    db.session.delete(he)
    db.session.commit()
    try:
        db.session.add(HeAuditLog(
            operacion    = "DELETE",
            contrato_id  = _cid,
            fecha_labor  = _fl,
            cedula       = _ced,
            nombre       = _nom,
            horas_rep    = _hrs,
            id_concepto  = _conc,
            tipo_he      = _tipo,
            estado_antes = _estado,
            datos_antes  = json.dumps(_datos, default=str),
            usuario_id   = current_user.id,
            usuario_nom  = current_user.nombre_completo,
            usuario_rol  = current_user.rol,
            ip           = request.remote_addr,
            fecha        = datetime.now(),
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
    return jsonify({"ok": True})


# ── API: eliminar múltiples registros (solo NEO) ─────────────────────────────
@he_bp.route("/api/he/bulk-delete", methods=["POST"])
@login_required
def api_he_bulk_delete():
    rol = current_user.rol.lower()
    if rol not in ("neo", "admin", "coordinador", "director", "supervisor", "analista"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    ids = request.get_json(silent=True) or []
    if not ids:
        return jsonify({"ok": False, "msg": "Sin IDs"}), 400
    # Coordinadores/supervisores/directores solo pueden borrar sus propios PENDIENTES
    if rol in ("coordinador", "director", "supervisor", "analista"):
        ids_contratos = _ids_contratos_usuario()
        registros = HoraExtra.query.filter(HoraExtra.id.in_(ids)).all()
        no_permiso = [r for r in registros if r.contrato_id not in ids_contratos]
        if no_permiso:
            return jsonify({"ok": False, "msg": "No tiene permiso para eliminar algunos de esos registros"}), 403
        ids = [r.id for r in registros]
        if not ids:
            return jsonify({"ok": False, "msg": "No hay registros seleccionados"}), 400
    registros_a_eliminar = HoraExtra.query.filter(HoraExtra.id.in_(ids)).all()
    # Nadie elimina registros de un corte CERRADO
    cortes_cerrados = HeCorte.query.filter_by(estado="CERRADO").all()
    for r in registros_a_eliminar:
        for c in cortes_cerrados:
            if (r.corte_id == c.id) or (
                    c.fecha_inicio <= r.fecha_labor <= c.fecha_fin
                    and (c.contrato_id == r.contrato_id or c.contrato_id is None)):
                return jsonify({"ok": False, "msg": f"El corte '{c.nombre}' está CERRADO. No se pueden eliminar sus registros."}), 422
    _snapshots = [(r.estado, r.to_dict(), r.contrato_id, r.fecha_labor, r.cedula,
                   r.horas_reportadas, r.id_concepto, r.tipo_he, r.nombre)
                  for r in registros_a_eliminar]
    deleted = len(registros_a_eliminar)
    HoraExtra.query.filter(HoraExtra.id.in_(ids)).delete(synchronize_session=False)
    db.session.commit()
    # Auditoría después del commit principal
    try:
        ip = request.remote_addr
        for (estado, datos, cid, fl, ced, hrs, conc, tipo, nom) in _snapshots:
            db.session.add(HeAuditLog(
                operacion    = "DELETE",
                contrato_id  = cid,
                fecha_labor  = fl,
                cedula       = ced,
                nombre       = nom,
                horas_rep    = hrs,
                id_concepto  = conc,
                tipo_he      = tipo,
                estado_antes = estado,
                datos_antes  = json.dumps(datos, default=str),
                usuario_id   = current_user.id,
                usuario_nom  = current_user.nombre_completo,
                usuario_rol  = current_user.rol,
                ip           = ip,
                fecha        = datetime.now(),
            ))
        db.session.commit()
    except Exception:
        db.session.rollback()
    return jsonify({"ok": True, "eliminados": deleted})


# ── NEO: página de validación ─────────────────────────────────────────────────
@he_bp.route("/neo/horas-extras")
@login_required
def he_neo():
    if current_user.rol.lower() not in ("neo", "admin"):
        abort(403)
    contratos = Contrato.query.filter_by(activo=True).order_by(Contrato.contrato).all()
    return render_template(
        "neo/horas_extras_validar.html",
        contratos=contratos,
        conceptos=CONCEPTOS_HE,
        title="Validar Horas Extras",
    )


# ── NEO: página de conciliación ───────────────────────────────────────────────
@he_bp.route("/neo/he-conciliacion")
@login_required
@permiso_requerido("horas_extras")
def he_conciliacion():
    contratos = Contrato.query.filter_by(activo=True).order_by(Contrato.contrato).all()
    return render_template("neo/he_conciliacion.html", contratos=contratos)


def _calc_valor_nomina(cedula, id_concepto, horas):
    """((salario * factor) / 220) * horas — retorna None si no hay salario."""
    if not horas:
        return None
    persona = Persona.query.filter_by(Documento=str(cedula)).first()
    if not persona or not persona.Salario:
        return None
    concepto = HeConcepto.query.filter_by(codigo=str(id_concepto)).first()
    factor = float(concepto.factor) if concepto else FACTOR_HE.get(str(id_concepto), 1.0)
    return round(float(persona.Salario) * factor / 220 * float(horas), 2)


def _parse_hora(val):
    """Extrae HH:MM de strings de hora del Excel (ej. 'Sat Dec 30 1899 05:30:00 GMT...')."""
    if not val:
        return None
    s = str(val).strip()
    # Buscar patrón HH:MM:SS en el string
    import re
    m = re.search(r'(\d{1,2}):(\d{2})(?::\d{2})?', s)
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}"
    return s[:20] if len(s) > 20 else s or None


# ── API: agregar registros desde conciliación ─────────────────────────────────
@he_bp.route("/api/he/conciliacion-agregar", methods=["POST"])
@login_required
@permiso_requerido("horas_extras")
def api_he_conciliacion_agregar():
    if current_user.rol.lower() not in ("neo", "admin"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    rows = request.get_json(silent=True) or []
    if not rows:
        return jsonify({"ok": False, "msg": "Sin datos"}), 400

    agregados = 0
    errores = []
    try:
        for row in rows:
            contrato_nombre = str(row.get("contrato", "")).strip()
            contrato = Contrato.query.filter(
                Contrato.contrato.ilike(contrato_nombre),
                Contrato.activo == True
            ).first()
            if not contrato:
                # intento coincidencia parcial
                contrato = Contrato.query.filter(
                    Contrato.contrato.ilike(f"%{contrato_nombre}%"),
                    Contrato.activo == True
                ).first()
            if not contrato:
                errores.append(f"Contrato no encontrado: {contrato_nombre}")
                continue

            fecha_str = str(row.get("fecha_labor", "")).strip()
            try:
                fecha = datetime.strptime(fecha_str, "%Y-%m-%d").date()
            except Exception:
                errores.append(f"Fecha inválida: {fecha_str}")
                continue

            cedula = str(row.get("cedula", "")).strip()
            if not cedula:
                errores.append(f"Cédula vacía en fila contrato={contrato_nombre}")
                continue

            id_conc = (lambda v: v.zfill(2) if v else v)(str(row.get("id_concepto", "")).strip())
            hrs_rep = float(row.get("horas_reportadas", 0) or 0)
            he = HoraExtra(
                contrato_id       = contrato.id,
                fecha_labor       = fecha,
                cedula            = cedula,
                nombre            = str(row.get("nombre", "")).strip() or None,
                recurso           = str(row.get("recurso", "")).strip() or None,
                placa             = str(row.get("placa", "")).strip() or None,
                hora_inicio       = _parse_hora(row.get("hora_inicio")),
                hora_fin          = _parse_hora(row.get("hora_fin")),
                id_concepto       = id_conc,
                horas_reportadas  = hrs_rep,
                horas_compensadas = float(row.get("horas_compensadas", 0) or 0),
                tipo_he           = str(row.get("tipo_he", "")).strip() or None,
                justificacion     = str(row.get("justificacion", "")).strip() or None,
                observacion       = str(row.get("observacion", "")).strip() or None,
                corte_id          = int(row["corte_id"]) if row.get("corte_id") else None,
                reportado_por_id  = current_user.id,
                estado            = "PENDIENTE",
                valor_extra_nomina = _calc_valor_nomina(cedula, id_conc, hrs_rep),
            )
            db.session.add(he)
            agregados += 1

        db.session.commit()
    except Exception as ex:
        db.session.rollback()
        return jsonify({"ok": False, "msg": str(ex)}), 500

    return jsonify({"ok": True, "agregados": agregados, "errores": errores})


# ── DIRECTOR: aprobación de horas extras de sus coordinadores ────────────────
def _puede_aprobar_director():
    return current_user.rol.lower() in ("director", "admin")


@he_bp.route("/horas-extras/aprobacion")
@login_required
def he_aprobacion_director():
    if not _puede_aprobar_director():
        abort(403)
    rol = current_user.rol.lower()
    puede_dashboard = rol in ("admin", "gerente") or current_user.tiene_permiso("dashboard_he")
    return render_template(
        "horas_extras/aprobacion_director.html",
        base_template="coordinador/navbarcoor.html",
        title="Aprobar horas extras",
        puede_dashboard=puede_dashboard,
    )


@he_bp.route("/api/he/aprobacion-director/stats")
@login_required
def api_he_aprobacion_director_stats():
    """Tarjetas de resumen para el panel del director."""
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    es_admin = current_user.rol.lower() == "admin"
    coord_ids = [] if es_admin else [j.coordinador_id for j in HeJerarquia.query.filter_by(director_id=current_user.id).all()]

    def _base_coords(q):
        return q if es_admin else q.filter(HoraExtra.reportado_por_id.in_(coord_ids or [-1]))

    # Pendientes
    pend_q    = _base_coords(HoraExtra.query.filter(HoraExtra.estado == ESTADO_PEND_DIRECTOR))
    pend_count = pend_q.count()
    pend_hrs   = pend_q.with_entities(db.func.coalesce(db.func.sum(HoraExtra.horas_reportadas), 0)).scalar()

    # Aprobadas: el director ya tomó una decisión de aprobación (aprobado_director_id set, estado distinto a PENDIENTE DIRECTOR y RECHAZADO DIRECTOR)
    aprob_q = _base_coords(HoraExtra.query.filter(
        HoraExtra.aprobado_director_id.isnot(None),
        HoraExtra.estado.notin_([ESTADO_PEND_DIRECTOR, ESTADO_RECH_DIRECTOR]),
    ))
    aprob_count = aprob_q.count()
    aprob_hrs   = aprob_q.with_entities(db.func.coalesce(db.func.sum(HoraExtra.horas_reportadas), 0)).scalar()

    # Rechazadas
    rech_q    = _base_coords(HoraExtra.query.filter(HoraExtra.estado == ESTADO_RECH_DIRECTOR))
    rech_count = rech_q.count()

    return jsonify({
        "ok": True,
        "pendientes": pend_count, "pendientes_hrs": float(pend_hrs or 0),
        "aprobadas":  aprob_count, "aprobadas_hrs": float(aprob_hrs or 0),
        "rechazadas": rech_count,
    })


@he_bp.route("/api/he/aprobacion-director/historial")
@login_required
def api_he_aprobacion_director_historial():
    """Historial de registros ya aprobados o rechazados por el director."""
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    es_admin      = current_user.rol.lower() == "admin"
    coord_ids     = [] if es_admin else [j.coordinador_id for j in HeJerarquia.query.filter_by(director_id=current_user.id).all()]
    estado_filtro = request.args.get("estado", "")  # "aprobadas" | "rechazadas" | ""

    # Base: el director ya tomó una acción (aprobado_director_id set)
    q = HoraExtra.query.filter(HoraExtra.aprobado_director_id.isnot(None))
    if not es_admin:
        q = q.filter(HoraExtra.reportado_por_id.in_(coord_ids or [-1]))

    if estado_filtro == "aprobadas":
        q = q.filter(HoraExtra.estado.notin_([ESTADO_PEND_DIRECTOR, ESTADO_RECH_DIRECTOR]))
    elif estado_filtro == "rechazadas":
        q = q.filter(HoraExtra.estado == ESTADO_RECH_DIRECTOR)
    else:
        # "todas" = las que el director ya procesó (no las que siguen pendientes)
        q = q.filter(HoraExtra.estado != ESTADO_PEND_DIRECTOR)

    registros = q.order_by(HoraExtra.fecha_aprob_director.desc()).limit(500).all()
    return jsonify({"ok": True, "registros": [
        {
            **r.to_dict(),
            "reportado_por":        r.reportado_por.nombre_completo if r.reportado_por else "",
            "aprobado_director_nom": r.aprobado_director.nombre_completo if r.aprobado_director else "",
        }
        for r in registros
    ]})


@he_bp.route("/api/he/aprobacion-director/cortes")
@login_required
def api_he_aprobacion_director_cortes():
    """Lista de cortes que tienen registros de los coordinadores del director."""
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    es_admin  = current_user.rol.lower() == "admin"
    coord_ids = [] if es_admin else [j.coordinador_id for j in HeJerarquia.query.filter_by(director_id=current_user.id).all()]

    q = db.session.query(HeCorte).join(HoraExtra, HoraExtra.corte_id == HeCorte.id)
    if not es_admin:
        q = q.filter(HoraExtra.reportado_por_id.in_(coord_ids or [-1]))
    cortes = q.distinct().order_by(HeCorte.fecha_inicio.desc()).all()
    return jsonify({"ok": True, "cortes": [
        {"id": c.id, "nombre": c.nombre, "fecha_inicio": str(c.fecha_inicio),
         "fecha_fin": str(c.fecha_fin), "estado": c.estado}
        for c in cortes
    ]})


@he_bp.route("/api/he/aprobacion-director/por-corte/<int:corte_id>")
@login_required
def api_he_aprobacion_director_por_corte(corte_id):
    """Todos los registros del director para un corte específico."""
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    es_admin  = current_user.rol.lower() == "admin"
    coord_ids = [] if es_admin else [j.coordinador_id for j in HeJerarquia.query.filter_by(director_id=current_user.id).all()]

    q = HoraExtra.query.filter(HoraExtra.corte_id == corte_id)
    if not es_admin:
        q = q.filter(HoraExtra.reportado_por_id.in_(coord_ids or [-1]))
    registros = q.order_by(HoraExtra.fecha_labor.desc(), HoraExtra.id.desc()).all()
    return jsonify({"ok": True, "registros": [
        {**r.to_dict(),
         "reportado_por": r.reportado_por.nombre_completo if r.reportado_por else "",
         "aprobado_director_nom": r.aprobado_director.nombre_completo if r.aprobado_director else ""}
        for r in registros
    ]})


@he_bp.route("/api/he/aprobacion-director")
@login_required
def api_he_aprobacion_director_list():
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    registros = _query_pend_director(current_user).order_by(
        HoraExtra.fecha_labor.desc(), HoraExtra.id.desc()).all()
    return jsonify({"ok": True, "registros": [
        {**r.to_dict(), "reportado_por": r.reportado_por.nombre_completo if r.reportado_por else ""}
        for r in registros
    ]})


@he_bp.route("/api/he/aprobacion-director", methods=["POST"])
@login_required
def api_he_aprobacion_director():
    if not _puede_aprobar_director():
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    d      = request.get_json(silent=True) or {}
    ids    = [int(i) for i in (d.get("ids") or []) if str(i).isdigit()]
    accion = (d.get("accion") or "").lower()
    motivo = (d.get("motivo") or "").strip()
    if not ids or accion not in ("aprobar", "rechazar"):
        return jsonify({"ok": False, "msg": "Solicitud inválida"}), 400
    if accion == "rechazar" and not motivo:
        return jsonify({"ok": False, "msg": "Indique el motivo del rechazo"}), 400

    # Solo los que de verdad le corresponden a este director y siguen pendientes
    registros = _query_pend_director(current_user).filter(HoraExtra.id.in_(ids)).all()
    if not registros:
        return jsonify({"ok": False, "msg": "Ninguno de los registros está pendiente de su aprobación"}), 404

    ahora = datetime.now()
    for r in registros:
        antes = r.to_dict()
        r.estado               = "PENDIENTE" if accion == "aprobar" else ESTADO_RECH_DIRECTOR
        r.aprobado_director_id = current_user.id
        r.fecha_aprob_director = ahora
        r.obs_director         = motivo or None
        _audit("APROBACION_DIRECTOR" if accion == "aprobar" else "RECHAZO_DIRECTOR", r,
               estado_antes=ESTADO_PEND_DIRECTOR, estado_desp=r.estado,
               datos_antes=antes, datos_desp=r.to_dict())
    db.session.commit()
    return jsonify({"ok": True, "procesados": len(registros)})


# ── API: validar registro (NEO/admin) ─────────────────────────────────────────
@he_bp.route("/api/he/<int:id>/validar", methods=["POST"])
@login_required
@permiso_requerido("horas_extras")
def api_he_validar(id):
    he = HoraExtra.query.get_or_404(id)
    d = request.get_json(silent=True) or {}
    if he.estado in ESTADOS_DIRECTOR:
        return jsonify({"ok": False, "msg": "Este registro aún no lo aprueba el director; NEO no puede validarlo."}), 409

    autorizacion = (d.get("autorizacion_neo") or "PENDIENTE").strip().upper()
    horas_auth   = d.get("horas_autorizadas")
    obs          = d.get("obs_neo", "").strip()

    if autorizacion not in ("CONFORME", "NO CONFORME", "DESCONTADA", "PENDIENTE"):
        autorizacion = "PENDIENTE"

    he.autorizacion_neo  = None if autorizacion == "PENDIENTE" else autorizacion
    if horas_auth is not None:
        he.horas_autorizadas = round(float(horas_auth), 2)
    elif autorizacion == "PENDIENTE":
        he.horas_autorizadas = None          # celda borrada → limpiar
    else:
        he.horas_autorizadas = he.horas_reportadas  # validación real sin especificar → usar reportadas
    he.obs_neo           = obs
    he.estado            = autorizacion
    if autorizacion in ("CONFORME", "NO CONFORME", "DESCONTADA"):
        he.validado_por_id  = current_user.id
        he.fecha_validacion = datetime.now()
    else:
        # PENDIENTE = sin validación → limpiar quién validó
        he.validado_por_id  = None
        he.fecha_validacion = None
    db.session.commit()
    return jsonify({
        "ok": True,
        "estado": he.estado,
        "horas_autorizadas":  he.horas_autorizadas,
        "horas_compensadas":  float(he.horas_compensadas or 0),
        "horas_reportadas":   float(he.horas_reportadas or 0),
        "validado_por":       current_user.nombre_completo if autorizacion != "PENDIENTE" else "",
        "fecha_validacion":   he.fecha_validacion.strftime("%Y-%m-%d %H:%M") if he.fecha_validacion else "",
    })


# ── API: subir evidencia NEO (imagen opcional para CONFORME / NO CONFORME / CONSILIADO) ─
_ALLOWED_IMG = {"png", "jpg", "jpeg", "gif", "webp"}

def _guardar_imagen(campo, he_id):
    """Guarda el archivo subido y retorna la ruta relativa o None."""
    f = request.files.get("imagen")
    if not f or not f.filename:
        return None
    ext = f.filename.rsplit(".", 1)[-1].lower()
    if ext not in _ALLOWED_IMG:
        return None
    folder = os.path.join(current_app.root_path, "static", "uploads", "he_evidencias")
    os.makedirs(folder, exist_ok=True)
    nombre = f"{he_id}_{campo}_{uuid.uuid4().hex[:8]}.{ext}"
    f.save(os.path.join(folder, nombre))
    return f"uploads/he_evidencias/{nombre}"


@he_bp.route("/api/he/<int:id>/evidencia-neo", methods=["POST"])
@login_required
@permiso_requerido("horas_extras")
def api_he_evidencia_neo(id):
    he = HoraExtra.query.get_or_404(id)
    ruta = _guardar_imagen("neo", id)
    if ruta:
        he.evidencia_neo = ruta
        db.session.commit()
    return jsonify({"ok": True, "evidencia_neo": he.evidencia_neo or ""})


@he_bp.route("/api/he/<int:id>/evidencia-consiliacion", methods=["POST"])
@login_required
@permiso_requerido("horas_extras")
def api_he_evidencia_consiliacion(id):
    if current_user.rol.lower() not in ("neo", "admin"):
        # Coordinador también puede subir su evidencia de consiliación
        he = HoraExtra.query.get_or_404(id)
        if he.contrato_id not in _ids_contratos_usuario():
            return jsonify({"ok": False, "msg": "No autorizado"}), 403
    he = HoraExtra.query.get_or_404(id)
    ruta = _guardar_imagen("cons", id)
    if ruta:
        he.evidencia_consiliacion = ruta
        db.session.commit()
    return jsonify({"ok": True, "evidencia_consiliacion": he.evidencia_consiliacion or ""})


# ── API: Resumen por contrato (todos los cortes) ─────────────────────────────
@he_bp.route("/api/he/resumen")
@login_required
def api_he_resumen():
    contrato_id = request.args.get("contrato_id", type=int)
    if not contrato_id:
        return jsonify({"ok": False, "msg": "contrato_id requerido"}), 400
    if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
        if contrato_id not in _ids_contratos_usuario():
            return jsonify({"ok": False, "msg": "No autorizado"}), 403

    corte_id    = request.args.get("corte_id",    type=int)
    fecha_desde = request.args.get("fecha_desde")
    fecha_hasta = request.args.get("fecha_hasta")

    q = HoraExtra.query.filter_by(contrato_id=contrato_id)
    # NEO no cuenta lo que aún está en manos del director
    if current_user.rol.lower() == "neo" or request.args.get("vista") == "neo":
        q = q.filter(db.or_(HoraExtra.estado.is_(None), HoraExtra.estado.notin_(ESTADOS_DIRECTOR)))
    if corte_id:
        q = q.filter(HoraExtra.corte_id == corte_id)
    elif fecha_desde and fecha_hasta:
        try:
            q = q.filter(HoraExtra.fecha_labor >= date.fromisoformat(fecha_desde),
                          HoraExtra.fecha_labor <= date.fromisoformat(fecha_hasta))
        except Exception:
            pass

    def _sum_rep(base):
        return float(base.with_entities(
            db.func.coalesce(db.func.sum(HoraExtra.horas_reportadas), 0)
        ).scalar() or 0)

    def _sum_auth(base):
        return float(base.with_entities(
            db.func.coalesce(db.func.sum(HoraExtra.horas_autorizadas), 0)
        ).scalar() or 0)

    q_conf    = q.filter(HoraExtra.estado == "CONFORME")
    q_noconf  = q.filter(HoraExtra.estado == "NO CONFORME")
    q_desc    = q.filter(HoraExtra.estado == "DESCONTADA")
    q_pend    = q.filter(HoraExtra.estado.notin_(["CONFORME","NO CONFORME","DESCONTADA"]))
    total              = q.count()
    hrs_reportadas     = _sum_rep(q)
    conformes          = q_conf.count()
    hrs_auth_conf      = _sum_auth(q_conf)
    hrs_auth_desc      = _sum_auth(q_desc)
    # Total aprobadas = autorizado conforme + autorizado descontado
    hrs_autorizadas    = hrs_auth_conf + hrs_auth_desc
    hrs_no_autorizadas = _sum_rep(q_noconf)
    hrs_pendientes     = _sum_rep(q_pend)
    # Reportadas de registros ya revisados (excluye pendientes)
    hrs_rep_revisadas  = _sum_rep(q_conf) + _sum_rep(q_noconf) + _sum_rep(q_desc)
    # Descontadas = reportadas revisadas - autorizadas (lo que no se aprobó)
    hrs_descontadas    = max(0, round(hrs_rep_revisadas - hrs_autorizadas, 1))

    # Normalizar codigo: "3" → "03" para display consistente
    codigos_db = [
        r[0] for r in
        q.with_entities(HoraExtra.id_concepto).distinct().all()
        if r[0]
    ]
    por_concepto = []
    vistos = set()
    for codigo_raw in sorted(codigos_db, key=lambda x: x.zfill(4)):
        codigo = codigo_raw.zfill(2)
        if codigo in vistos:
            continue
        vistos.add(codigo)
        nombre = CONCEPTOS_HE.get(codigo) or CONCEPTOS_HE.get(codigo_raw) or codigo
        qc       = q.filter(HoraExtra.id_concepto.in_([codigo_raw, codigo]))
        ct_total = qc.count()
        if ct_total == 0:
            continue
        qc_conf  = qc.filter(HoraExtra.estado == "CONFORME")
        qc_desc  = qc.filter(HoraExtra.estado == "DESCONTADA")
        por_concepto.append({
            "codigo":         codigo,
            "nombre":         nombre,
            "total":          ct_total,
            "conformes":      qc_conf.count(),
            "hrs_reportadas": _sum_rep(qc),
            "hrs_autorizadas":_sum_auth(qc_conf) + _sum_auth(qc_desc),
        })

    try:
        return jsonify({
            "ok": True,
            "total": total,
            "hrs_reportadas":     hrs_reportadas,
            "conformes":          conformes,
            "hrs_autorizadas":    hrs_autorizadas,
            "hrs_auth_conf":      hrs_auth_conf,
            "hrs_no_autorizadas": hrs_no_autorizadas,
            "hrs_descontadas":    hrs_descontadas,
            "hrs_rep_revisadas":  hrs_rep_revisadas,
            "hrs_pendientes":     hrs_pendientes,
            "por_concepto":       por_concepto,
        })
    except Exception as e:
        import traceback
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


# ── API: KPIs ────────────────────────────────────────────────────────────────
@he_bp.route("/api/he/kpis")
@login_required
def api_he_kpis():
    q = HoraExtra.query

    # Coordinadores/directores/supervisores solo ven sus contratos
    if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
        q = q.filter(HoraExtra.contrato_id.in_(_ids_contratos_usuario()))

    contrato_id = request.args.get("contrato_id", type=int)
    mes         = request.args.get("mes", "")
    corte_id    = request.args.get("corte_id", type=int)
    fecha_desde = request.args.get("fecha_desde", "")
    fecha_hasta = request.args.get("fecha_hasta", "")
    id_concepto = request.args.get("id_concepto", "")

    if contrato_id:
        q = q.filter(HoraExtra.contrato_id == contrato_id)

    if corte_id:
        corte_obj = db.session.get(HeCorte, corte_id)
        if corte_obj:
            from sqlalchemy import or_ as sa_or
            q = q.filter(sa_or(
                HoraExtra.corte_id == corte_id,
                db.and_(
                    HoraExtra.fecha_labor >= corte_obj.fecha_inicio,
                    HoraExtra.fecha_labor <= corte_obj.fecha_fin,
                )
            ))
        else:
            q = q.filter(HoraExtra.corte_id == corte_id)

    if not corte_id:
        if fecha_desde:
            try:
                q = q.filter(HoraExtra.fecha_labor >= date.fromisoformat(fecha_desde))
            except Exception:
                pass
        if fecha_hasta:
            try:
                q = q.filter(HoraExtra.fecha_labor <= date.fromisoformat(fecha_hasta))
            except Exception:
                pass
    if mes and not fecha_desde and not fecha_hasta:
        try:
            year, month = mes.split("-")
            q = q.filter(
                db.extract("year",  HoraExtra.fecha_labor) == int(year),
                db.extract("month", HoraExtra.fecha_labor) == int(month),
            )
        except Exception:
            pass
    if id_concepto:
        q = q.filter(HoraExtra.id_concepto == id_concepto)

    from sqlalchemy import case as sa_case, func as sa_func
    try:
        row = q.with_entities(
            sa_func.count().label("total"),
            sa_func.sum(sa_case((HoraExtra.estado == "PENDIENTE",   1), else_=0)).label("pendientes"),
            sa_func.sum(sa_case((HoraExtra.estado == "CONFORME",    1), else_=0)).label("conformes"),
            sa_func.sum(sa_case((HoraExtra.estado == "NO CONFORME", 1), else_=0)).label("no_conformes"),
            sa_func.sum(sa_case((HoraExtra.estado == "DESCONTADA",  1), else_=0)).label("descontadas"),
            sa_func.coalesce(sa_func.sum(HoraExtra.horas_reportadas), 0).label("hrs_rep"),
            sa_func.coalesce(sa_func.sum(HoraExtra.horas_autorizadas), 0).label("hrs_auth"),
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "CONFORME",    HoraExtra.horas_reportadas), else_=0)), 0).label("hrs_conf"),
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "NO CONFORME", HoraExtra.horas_reportadas), else_=0)), 0).label("hrs_noconf"),
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "DESCONTADA",  HoraExtra.horas_reportadas), else_=0)), 0).label("hrs_desc"),
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "PENDIENTE",   HoraExtra.horas_reportadas), else_=0)), 0).label("hrs_pend"),
            # Horas autorizadas por estado (horas_autorizadas field, not reportadas)
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "CONFORME",   HoraExtra.horas_autorizadas), else_=0)), 0).label("hrs_conf_auth"),
            sa_func.coalesce(sa_func.sum(sa_case((HoraExtra.estado == "DESCONTADA", HoraExtra.horas_autorizadas), else_=0)), 0).label("hrs_desc_auth"),
            # Hrs reportadas solo de registros revisados (excluye PENDIENTE y vacío)
            sa_func.coalesce(sa_func.sum(sa_case(
                (HoraExtra.estado.in_(["CONFORME", "NO CONFORME", "DESCONTADA"]), HoraExtra.horas_reportadas),
                else_=0
            )), 0).label("hrs_rep_revisadas"),
            sa_func.coalesce(sa_func.sum(HoraExtra.horas_compensadas), 0).label("hrs_comp"),
        ).one()
        # Total aprobadas = autorizado conforme + autorizado descontado
        hrs_conf_auth    = float(row.hrs_conf_auth)
        hrs_desc_auth    = float(row.hrs_desc_auth)
        hrs_rep_revisadas = float(row.hrs_rep_revisadas)
        hrs_autorizadas  = hrs_conf_auth + hrs_desc_auth
        hrs_descontadas  = max(0, round(hrs_rep_revisadas - hrs_autorizadas, 1))
        return jsonify({
            "total":              row.total,
            "pendientes":         row.pendientes,
            "conformes":          row.conformes,
            "no_conformes":       row.no_conformes,
            "descontadas":        row.descontadas,
            "hrs_reportadas":     float(row.hrs_rep),
            "hrs_conformes":      float(row.hrs_conf),
            "hrs_no_conformes":   float(row.hrs_noconf),
            "hrs_descontadas":    hrs_descontadas,
            "hrs_pendientes":     float(row.hrs_pend),
            "hrs_autorizadas":    hrs_autorizadas,
            "hrs_conf_auth":      hrs_conf_auth,
            "hrs_desc_auth":      hrs_desc_auth,
            "hrs_rep_revisadas":  hrs_rep_revisadas,
            "hrs_compensadas":    float(row.hrs_comp),
        })
    except Exception as e:
        import traceback
        return jsonify({"error": str(e), "trace": traceback.format_exc()}), 500


# ── API: ranking de contratos por horas ──────────────────────────────────────
@he_bp.route("/api/he/ranking-contratos")
@login_required
def api_he_ranking_contratos():
    from sqlalchemy import func as sa_func, or_ as sa_or
    from app.models.hora_extra import CONCEPTOS_HE

    corte_id    = request.args.get("corte_id", type=int)
    fecha_desde = request.args.get("fecha_desde", "")
    fecha_hasta = request.args.get("fecha_hasta", "")
    _cids_r     = [int(x) for x in request.args.getlist("contrato_id") if x]

    # Restricción por contratos asignados al usuario (no admin/gerente)
    _rol_r = current_user.rol.lower()
    if _rol_r not in ("admin", "gerente"):
        _noms_r = [uc.contrato for uc in UserContrato.query.filter_by(user_id=current_user.id).all()]
        _ids_r  = {c.id for c in Contrato.query.filter(Contrato.contrato.in_(_noms_r)).all()} if _noms_r else set()
        _cids_r = [cid for cid in _cids_r if cid in _ids_r] if _cids_r else list(_ids_r)

    q = db.session.query(
        HoraExtra.contrato_id,
        HoraExtra.id_concepto,
        HoraExtra.cedula,
        HoraExtra.nombre,
        sa_func.sum(HoraExtra.horas_reportadas).label("hrs"),
        sa_func.sum(HoraExtra.horas_autorizadas).label("hrs_auth"),
    )

    if _cids_r:
        q = q.filter(HoraExtra.contrato_id.in_(_cids_r))

    if corte_id:
        corte_obj = db.session.get(HeCorte, corte_id)
        if corte_obj:
            q = q.filter(sa_or(
                HoraExtra.corte_id == corte_id,
                db.and_(
                    HoraExtra.fecha_labor >= corte_obj.fecha_inicio,
                    HoraExtra.fecha_labor <= corte_obj.fecha_fin,
                )
            ))
    else:
        if fecha_desde:
            try:
                q = q.filter(HoraExtra.fecha_labor >= date.fromisoformat(fecha_desde))
            except Exception:
                pass
        if fecha_hasta:
            try:
                q = q.filter(HoraExtra.fecha_labor <= date.fromisoformat(fecha_hasta))
            except Exception:
                pass

    rows = q.group_by(
        HoraExtra.contrato_id, HoraExtra.id_concepto, HoraExtra.cedula, HoraExtra.nombre
    ).all()

    # Construir jerarquía: contrato → concepto → técnico
    contratos_map = {}
    for contrato_id_val, concepto, cedula, nombre, hrs, hrs_auth in rows:
        contrato_obj = Contrato.query.get(contrato_id_val)
        if not contrato_obj:
            continue
        nombre_contrato = contrato_obj.contrato
        hrs_f      = float(hrs or 0)
        hrs_auth_f = float(hrs_auth or 0)

        if nombre_contrato not in contratos_map:
            contratos_map[nombre_contrato] = {"nombre": nombre_contrato, "hrs": 0, "hrs_auth": 0, "conceptos": {}}
        contratos_map[nombre_contrato]["hrs"]      += hrs_f
        contratos_map[nombre_contrato]["hrs_auth"] += hrs_auth_f

        concepto_pad = (concepto or "").strip().zfill(2) if concepto else ""
        tipo = CONCEPTOS_HE.get(concepto_pad, concepto_pad)
        clave_conc = concepto_pad
        if clave_conc not in contratos_map[nombre_contrato]["conceptos"]:
            contratos_map[nombre_contrato]["conceptos"][clave_conc] = {
                "concepto": concepto_pad, "tipo": tipo, "hrs": 0, "hrs_auth": 0, "tecnicos": []
            }
        contratos_map[nombre_contrato]["conceptos"][clave_conc]["hrs"]      += hrs_f
        contratos_map[nombre_contrato]["conceptos"][clave_conc]["hrs_auth"] += hrs_auth_f
        tecs = contratos_map[nombre_contrato]["conceptos"][clave_conc]["tecnicos"]
        tec_key = cedula or ""
        existing = next((t for t in tecs if t["cedula"] == tec_key), None)
        if existing:
            existing["hrs"]      += hrs_f
            existing["hrs_auth"] += hrs_auth_f
        else:
            tecs.append({"cedula": tec_key, "nombre": nombre or "", "hrs": hrs_f, "hrs_auth": hrs_auth_f})

    # Convertir a lista ordenada
    result = []
    for c in sorted(contratos_map.values(), key=lambda x: x["hrs"], reverse=True):
        conceptos = sorted(c["conceptos"].values(), key=lambda x: x["hrs"], reverse=True)
        for conc in conceptos:
            conc["tecnicos"] = sorted(conc["tecnicos"], key=lambda x: x["hrs"], reverse=True)[:10]
        c["conceptos"] = conceptos
        result.append(c)

    return jsonify(result)


# ══════════════════════════════════════════════════════════════════════════════
# CORTES
# ══════════════════════════════════════════════════════════════════════════════

@he_bp.route("/api/he/cortes")
@login_required
def api_he_cortes_list():
    """Lista de cortes, opcionalmente filtrado por contrato."""
    from sqlalchemy.orm import joinedload
    contrato_id = request.args.get("contrato_id", type=int)
    q = HeCorte.query.options(
        joinedload(HeCorte.contrato),
        joinedload(HeCorte.creado_por),
        joinedload(HeCorte.cerrado_por),
    )
    if contrato_id:
        # Incluir cortes del contrato específico Y cortes globales (contrato_id=null)
        q = q.filter((HeCorte.contrato_id == contrato_id) | (HeCorte.contrato_id == None))
    elif current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
        ids = _ids_contratos_usuario()
        # Sus cortes específicos + cortes globales (que pueden contener sus registros)
        q = q.filter((HeCorte.contrato_id.in_(ids)) | (HeCorte.contrato_id == None))
    cortes = q.order_by(HeCorte.fecha_inicio.desc()).all()

    # Ocultar cortes globales (contrato_id=null) cuando ya existe al menos un corte
    # de contrato específico para el mismo período.
    periodos_con_especifico = {
        (c.fecha_inicio, c.fecha_fin)
        for c in cortes if c.contrato_id is not None
    }
    dedup = [
        c for c in cortes
        if c.contrato_id is not None
        or (c.fecha_inicio, c.fecha_fin) not in periodos_con_especifico
    ]

    return jsonify([c.to_dict() for c in dedup])


@he_bp.route("/api/he/cortes", methods=["POST"])
@login_required
def api_he_cortes_crear():
    """Crear un nuevo corte (y opcionalmente asignar registros sueltos a él)."""
    import traceback
    try:
        d = request.get_json(silent=True) or {}
        fi = d.get("fecha_inicio")
        ff = d.get("fecha_fin")
        nombre = d.get("nombre", "").strip()
        if not fi or not ff:
            return jsonify({"ok": False, "msg": "fecha_inicio y fecha_fin son requeridos"}), 400

        fecha_inicio = date.fromisoformat(fi)
        fecha_fin    = date.fromisoformat(ff)
        if not nombre:
            meses = ["Ene","Feb","Mar","Abr","May","Jun","Jul","Ago","Sep","Oct","Nov","Dic"]
            nombre = f"{fecha_inicio.day} {meses[fecha_inicio.month-1]} – {fecha_fin.day} {meses[fecha_fin.month-1]} {fecha_fin.year}"

        contrato_id = d.get("contrato_id") or None

        # Bloquear si ya existe un corte con el mismo rango (global o para el mismo contrato)
        duplicado = HeCorte.query.filter(
            HeCorte.fecha_inicio == fecha_inicio,
            HeCorte.fecha_fin    == fecha_fin,
            HeCorte.contrato_id  == contrato_id,
        ).first()
        if duplicado:
            return jsonify({"ok": False, "msg": f"Ya existe un corte para ese rango de fechas: '{duplicado.nombre}' (id={duplicado.id})"}), 409

        # Si se pide un corte por contrato pero ya existe uno global para ese rango, rechazar
        if contrato_id:
            global_existente = HeCorte.query.filter(
                HeCorte.fecha_inicio == fecha_inicio,
                HeCorte.fecha_fin    == fecha_fin,
                HeCorte.contrato_id  == None,
            ).first()
            if global_existente:
                return jsonify({"ok": False, "msg": f"Ya existe un corte global (Todos) para ese rango: '{global_existente.nombre}'. Los registros de ese contrato ya están incluidos."}), 409

        corte = HeCorte(
            nombre        = nombre,
            fecha_inicio  = fecha_inicio,
            fecha_fin     = fecha_fin,
            contrato_id   = contrato_id,
            estado        = "ABIERTO",
            creado_por_id = current_user.id,
        )
        db.session.add(corte)
        db.session.flush()  # obtener id

        # Asignar registros dentro del período a este corte
        q = HoraExtra.query.filter(
            HoraExtra.fecha_labor >= fecha_inicio,
            HoraExtra.fecha_labor <= fecha_fin,
            HoraExtra.corte_id == None,
        )
        if contrato_id:
            q = q.filter(HoraExtra.contrato_id == contrato_id)
        asignados = q.update({"corte_id": corte.id}, synchronize_session=False)

        db.session.commit()
        return jsonify({"ok": True, "corte": corte.to_dict(), "registros_asignados": asignados})
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


@he_bp.route("/api/he/cortes/<int:corte_id>/cerrar", methods=["POST"])
@login_required
def api_he_cortes_cerrar(corte_id):
    """Cerrar un corte activo."""
    corte = HeCorte.query.get_or_404(corte_id)
    if corte.estado == "CERRADO":
        return jsonify({"ok": False, "msg": "El corte ya está cerrado"}), 400
    d = request.get_json(silent=True) or {}
    corte.estado         = "CERRADO"
    corte.cerrado_por_id = current_user.id
    corte.fecha_cierre   = datetime.now()
    corte.observacion    = d.get("observacion", corte.observacion)
    db.session.commit()
    return jsonify({"ok": True, "corte": corte.to_dict()})


@he_bp.route("/api/he/cortes/<int:corte_id>/abrir", methods=["POST"])
@login_required
def api_he_cortes_abrir(corte_id):
    """Reabrir un corte cerrado."""
    corte = HeCorte.query.get_or_404(corte_id)
    if corte.estado != "CERRADO":
        return jsonify({"ok": False, "msg": "El corte no está cerrado"}), 400
    corte.estado         = "ABIERTO"
    corte.cerrado_por_id = None
    corte.fecha_cierre   = None
    db.session.commit()
    return jsonify({"ok": True, "corte": corte.to_dict()})


@he_bp.route("/api/he/cortes/<int:corte_id>", methods=["DELETE"])
@login_required
def api_he_cortes_eliminar(corte_id):
    import traceback
    try:
        corte = HeCorte.query.get_or_404(corte_id)
        # Coordinadores solo pueden eliminar cortes de sus contratos o cortes globales vacíos
        if current_user.rol.lower() in ("coordinador", "director", "supervisor", "analista"):
            ids = _ids_contratos_usuario()
            if corte.contrato_id is not None and corte.contrato_id not in ids:
                return jsonify({"ok": False, "msg": "Sin permiso para eliminar este corte"}), 403
            if corte.contrato_id is None:
                # Corte global: solo eliminable si no tiene registros de otros contratos
                registros_otros = HoraExtra.query.filter(
                    HoraExtra.corte_id == corte_id,
                    ~HoraExtra.contrato_id.in_(ids)
                ).count()
                if registros_otros > 0:
                    return jsonify({"ok": False, "msg": f"Este corte global tiene {registros_otros} registro(s) de otros contratos y no puede eliminarse"}), 403
        eliminar_registros = request.args.get("eliminar_registros", "false").lower() == "true"
        if eliminar_registros:
            n = HoraExtra.query.filter_by(corte_id=corte_id).delete(synchronize_session=False)
        else:
            n = 0
            HoraExtra.query.filter_by(corte_id=corte_id).update({"corte_id": None}, synchronize_session=False)
        db.session.delete(corte)
        db.session.commit()
        return jsonify({"ok": True, "registros_eliminados": n})
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "error": str(e), "trace": traceback.format_exc()}), 500


@he_bp.route("/api/he/config/verificar-clave", methods=["POST"])
@login_required
def api_he_verificar_clave():
    d = request.get_json() or {}
    clave_enviada = d.get("clave", "")
    password_guardada = HeConfig.get("password_corte_cerrado", "")
    if not password_guardada:
        return jsonify({"ok": True})  # sin contraseña configurada = libre
    ok = clave_enviada == password_guardada
    return jsonify({"ok": ok})


@he_bp.route("/api/he/cortes/<int:corte_id>")
@login_required
def api_he_cortes_detalle(corte_id):
    """Registros de un corte específico."""
    from sqlalchemy.orm import joinedload
    corte = HeCorte.query.options(
        joinedload(HeCorte.contrato),
        joinedload(HeCorte.creado_por),
        joinedload(HeCorte.cerrado_por),
    ).get_or_404(corte_id)
    registros = HoraExtra.query.filter_by(corte_id=corte_id).order_by(HoraExtra.fecha_labor).all()
    return jsonify({
        "corte":     corte.to_dict(),
        "registros": [r.to_dict() for r in registros],
    })


# ── HE Conceptos CRUD ────────────────────────────────────────────────────────

@he_bp.route("/neo/he-conceptos")
@login_required
def page_he_conceptos():
    return render_template("neo/he_conceptos.html")


@he_bp.route("/api/he/conceptos", methods=["GET"])
@login_required
def api_he_conceptos_list():
    items = HeConcepto.query.order_by(HeConcepto.codigo).all()
    return jsonify([c.to_dict() for c in items])


@he_bp.route("/api/he/conceptos", methods=["POST"])
@login_required
def api_he_conceptos_create():
    data = request.get_json(force=True)
    codigo = str(data.get("codigo", "")).strip().zfill(2) if data.get("codigo") else None
    if not codigo or not data.get("nombre") or data.get("factor") is None:
        return jsonify({"error": "codigo, nombre y factor son requeridos"}), 400
    if HeConcepto.query.filter_by(codigo=codigo).first():
        return jsonify({"error": f"Ya existe concepto con código {codigo}"}), 409
    c = HeConcepto(
        codigo=codigo,
        nombre=str(data["nombre"]).strip(),
        factor=float(data["factor"]),
        activo=bool(data.get("activo", True)),
    )
    db.session.add(c)
    db.session.commit()
    return jsonify(c.to_dict()), 201


@he_bp.route("/api/he/conceptos/<int:cid>", methods=["PUT"])
@login_required
def api_he_conceptos_update(cid):
    c = HeConcepto.query.get_or_404(cid)
    data = request.get_json(force=True)
    if "codigo" in data:
        c.codigo = str(data["codigo"]).strip().zfill(2)
    if "nombre" in data:
        c.nombre = str(data["nombre"]).strip()
    if "factor" in data:
        c.factor = float(data["factor"])
    if "activo" in data:
        c.activo = bool(data["activo"])
    db.session.commit()
    return jsonify(c.to_dict())


@he_bp.route("/api/he/conceptos/<int:cid>", methods=["DELETE"])
@login_required
def api_he_conceptos_delete(cid):
    c = HeConcepto.query.get_or_404(cid)
    db.session.delete(c)
    db.session.commit()
    return jsonify({"ok": True})


# ── API: valor extra nómina agrupado contrato→tipo→técnico ───────────────────

@he_bp.route("/api/he/valor-extra-nomina")
@login_required
def api_he_valor_extra_nomina():
    params = request.args
    q = HoraExtra.query
    _cids = [int(x) for x in params.getlist("contrato_id") if x]
    # Restricción por contratos asignados al usuario (no admin/gerente)
    _rol_v = current_user.rol.lower()
    if _rol_v not in ("admin", "gerente"):
        _noms = [uc.contrato for uc in UserContrato.query.filter_by(user_id=current_user.id).all()]
        _ids_p = {c.id for c in Contrato.query.filter(Contrato.contrato.in_(_noms)).all()} if _noms else set()
        _cids = [cid for cid in _cids if cid in _ids_p] if _cids else list(_ids_p)
    if _cids:
        q = q.filter(HoraExtra.contrato_id.in_(_cids))
    if params.get("corte_id"):
        q = q.filter(HoraExtra.corte_id == int(params["corte_id"]))
    if params.get("mes"):
        y, m = params["mes"].split("-")
        q = q.filter(db.extract("year", HoraExtra.fecha_labor) == int(y),
                     db.extract("month", HoraExtra.fecha_labor) == int(m))
    if params.get("fecha_desde"):
        q = q.filter(HoraExtra.fecha_labor >= date.fromisoformat(params["fecha_desde"]))
    if params.get("fecha_hasta"):
        q = q.filter(HoraExtra.fecha_labor <= date.fromisoformat(params["fecha_hasta"]))

    registros = q.all()

    # Cargar salarios y factores en memoria para eficiencia
    cedulas = {r.cedula for r in registros}
    salarios = {p.Documento: float(p.Salario)
                for p in Persona.query.filter(Persona.Documento.in_(cedulas), Persona.Salario.isnot(None)).all()}
    factores = {c.codigo: float(c.factor) for c in HeConcepto.query.all()}

    def val(cedula, id_concepto, horas):
        if not horas:
            return 0
        sal = salarios.get(cedula)
        if not sal:
            return 0
        fac = factores.get(str(id_concepto), FACTOR_HE.get(str(id_concepto), 1.0))
        return round(sal * fac / 220 * float(horas), 2)

    contratos = {}
    for r in registros:
        cid = r.contrato_id
        cname = r.contrato.contrato if r.contrato else ""
        if cid not in contratos:
            contratos[cid] = {"nombre": cname, "contrato_id": cid,
                               "valor_rep": 0, "valor_auth": 0, "valor_pend": 0,
                               "hrs_rep": 0, "hrs_auth": 0, "hrs_pend": 0, "tecnicos": {}}

        vr = val(r.cedula, r.id_concepto, r.horas_reportadas)
        va = val(r.cedula, r.id_concepto, r.horas_autorizadas) if r.horas_autorizadas else 0
        hrs_rep  = float(r.horas_reportadas  or 0)
        hrs_auth = float(r.horas_autorizadas or 0)
        es_pendiente = not r.estado or r.estado.upper() == "PENDIENTE"

        contratos[cid]["valor_rep"]  += vr
        contratos[cid]["valor_auth"] += va
        contratos[cid]["hrs_rep"]    += hrs_rep
        contratos[cid]["hrs_auth"]   += hrs_auth
        if es_pendiente:
            contratos[cid]["valor_pend"] += vr
            contratos[cid]["hrs_pend"]   += hrs_rep

        tk = r.cedula
        tecs = contratos[cid]["tecnicos"]
        if tk not in tecs:
            tecs[tk] = {"cedula": tk, "nombre": r.nombre or "",
                        "valor_rep": 0, "valor_auth": 0, "valor_pend": 0,
                        "hrs_rep": 0, "hrs_auth": 0, "hrs_pend": 0, "conceptos": {}}
        tecs[tk]["valor_rep"]  += vr
        tecs[tk]["valor_auth"] += va
        tecs[tk]["hrs_rep"]    += hrs_rep
        tecs[tk]["hrs_auth"]   += hrs_auth
        if es_pendiente:
            tecs[tk]["valor_pend"] += vr
            tecs[tk]["hrs_pend"]   += hrs_rep

        ck = r.id_concepto or ""
        concs = tecs[tk]["conceptos"]
        if ck not in concs:
            concs[ck] = {"codigo": ck,
                         "tipo": r.tipo_he or CONCEPTOS_HE.get(ck, ck),
                         "valor_rep": 0, "valor_auth": 0,
                         "hrs_rep": 0, "hrs_auth": 0}
        concs[ck]["valor_rep"]  += vr
        concs[ck]["valor_auth"] += va
        concs[ck]["hrs_rep"]    += hrs_rep
        concs[ck]["hrs_auth"]   += hrs_auth

    result = []
    for c in sorted(contratos.values(), key=lambda x: -x["valor_rep"]):
        tec_list = sorted(c["tecnicos"].values(), key=lambda t: -t["valor_rep"])
        for t in tec_list:
            t["conceptos"] = sorted(t["conceptos"].values(), key=lambda x: -x["valor_rep"])
        c["tecnicos"] = tec_list
        result.append(c)

    return jsonify(result)


# ── API: recalcular valor_extra_nomina en todos los registros ────────────────

@he_bp.route("/api/he/diagnostico-valores")
@login_required
def api_he_diagnostico_valores():
    """Retorna por qué registros no tienen valor_extra_nomina calculado."""
    if current_user.rol.lower() not in ("neo", "admin"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403

    salarios = {p.Documento: float(p.Salario) if p.Salario else None
                for p in Persona.query.all()}
    factores = {c.codigo: float(c.factor) for c in HeConcepto.query.all()}

    sin_valor = HoraExtra.query.filter(HoraExtra.valor_extra_nomina.is_(None)).all()

    razones = {"sin_salario_en_personas": [], "salario_nulo": [], "sin_horas": [], "sin_concepto": []}
    total = len(sin_valor)

    cedulas_sin_persona = set()
    cedulas_sin_salario = set()

    for he in sin_valor:
        if not he.horas_reportadas:
            razones["sin_horas"].append(he.id)
            continue
        if he.cedula not in salarios:
            cedulas_sin_persona.add(he.cedula)
            razones["sin_salario_en_personas"].append(he.cedula)
        elif not salarios[he.cedula]:
            cedulas_sin_salario.add(he.cedula)
            razones["salario_nulo"].append(he.cedula)

    return jsonify({
        "total_sin_valor": total,
        "sin_horas_reportadas": len(razones["sin_horas"]),
        "cedulas_sin_persona_en_bd": sorted(cedulas_sin_persona),
        "cedulas_con_salario_nulo": sorted(cedulas_sin_salario),
        "resumen": {
            "sin_persona": len(cedulas_sin_persona),
            "salario_nulo": len(cedulas_sin_salario),
            "sin_horas": len(razones["sin_horas"]),
        }
    })


@he_bp.route("/api/he/normalizar-conceptos", methods=["POST"])
@login_required
def api_he_normalizar_conceptos():
    """Rellena id_concepto con cero a la izquierda: '3' → '03'."""
    if current_user.rol.lower() not in ("neo", "admin"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    registros = HoraExtra.query.filter(
        db.func.length(HoraExtra.id_concepto) < 2
    ).all()
    actualizados = 0
    for he in registros:
        if he.id_concepto:
            he.id_concepto = he.id_concepto.strip().zfill(2)
            he.tipo_he = CONCEPTOS_HE.get(he.id_concepto, he.tipo_he)
            actualizados += 1
    db.session.commit()
    return jsonify({"ok": True, "actualizados": actualizados})


@he_bp.route("/api/he/recalcular-valores", methods=["POST"])
@login_required
def api_he_recalcular_valores():
    if current_user.rol.lower() not in ("neo", "admin"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403
    salarios = {p.Documento: float(p.Salario)
                for p in Persona.query.filter(Persona.Salario.isnot(None)).all()}
    factores = {c.codigo: float(c.factor) for c in HeConcepto.query.all()}
    actualizados = 0
    for he in HoraExtra.query.all():
        sal = salarios.get(he.cedula)
        if not sal or not he.horas_reportadas:
            continue
        fac = factores.get(he.id_concepto, FACTOR_HE.get(he.id_concepto, 1.0))
        he.valor_extra_nomina = round(sal * fac / 220 * float(he.horas_reportadas), 2)
        actualizados += 1
    db.session.commit()
    return jsonify({"ok": True, "actualizados": actualizados})


@he_bp.route("/api/he/rellenar-nombres", methods=["POST"])
@login_required
def api_he_rellenar_nombres():
    """Rellena nombre (y valor_extra_nomina) en registros donde la cédula ya existe en Personas."""
    if current_user.rol.lower() not in ("neo", "admin"):
        return jsonify({"ok": False, "msg": "No autorizado"}), 403

    personas = {p.Documento: p for p in Persona.query.all()}
    factores  = {c.codigo: float(c.factor) for c in HeConcepto.query.all()}

    sin_nombre = HoraExtra.query.filter(
        (HoraExtra.nombre == None) | (HoraExtra.nombre == "")
    ).all()

    actualizados = 0
    for he in sin_nombre:
        persona = personas.get(he.cedula)
        if not persona:
            continue
        he.nombre = persona.Nombre
        if not he.valor_extra_nomina and persona.Salario and he.horas_reportadas:
            fac = factores.get(he.id_concepto, FACTOR_HE.get(he.id_concepto, 1.0))
            he.valor_extra_nomina = round(float(persona.Salario) * fac / 220 * float(he.horas_reportadas), 2)
        actualizados += 1

    db.session.commit()
    return jsonify({"ok": True, "actualizados": actualizados, "sin_nombre_total": len(sin_nombre)})
