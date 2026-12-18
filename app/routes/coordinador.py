
import uuid
import os
import json
import re

from flask import (
    Blueprint,
    render_template,
    request,
    flash,
    redirect,
    url_for,
    jsonify,
    send_from_directory,
    current_app,
    abort
)
from werkzeug.utils import secure_filename

from flask_login import (
    login_required,
    current_user
)

from app.extensions import db

from app.models.distribucion_operativa import DistribucionOperativa
from app.models.recurso_contrato import RecursoContrato
from app.models.placa_contrato import PlacaContrato
from app.models.meta_operativa import MetaOperativa
from app.models.actividad import Actividad
from app.models.accion_tomar import AccionTomar
from app.models.parametro_coor import ParametroCoor
from app.models.reporte_operacional import ReporteOperacional

from app.models.persona import (
    Persona
)
from datetime import (
    datetime,
    timedelta,
    time as dt_time
)
from app.models.contrato import (
    Contrato
)
from app.models.user import User
from app.models.user_contrato import UserContrato
from app.models.semaforo import SemaforoCalificacion
from app.routes.notificaciones import crear_notificacion

coordinador = Blueprint(
    "coordinador",
    __name__
)


def parsear_hora(valor):
    if not valor:
        return None
    try:
        partes = str(valor).strip().split(":")
        return dt_time(
            int(partes[0]),
            int(partes[1]),
            int(partes[2]) if len(partes) > 2 else 0
        )
    except Exception:
        return None


def parsear_meta(valor):
    if not valor:
        return None
    try:
        # "2.457.051" → quitar puntos de miles → float
        return float(str(valor).strip().replace(".", "").replace(",", "."))
    except Exception:
        return None


def formatear_coordenada(valor, posicion_coma):
    """
    Normaliza coordenadas al formato con coma decimal.
    Casos:
      - Ya tiene coma            → devuelve tal cual
      - Tiene punto real decimal → reemplaza punto por coma  (-74.638 → -74,638)
      - Float .0 de pandas       → trata como entero         (-4493839.0 → -44,93839)
      - Entero puro              → inserta coma en posición   36364567 → 3,6364567
    """
    if not valor:
        return ""
    s = str(valor).strip()
    if not s or s.lower() in ("nan", "none", ""):
        return ""

    # Ya tiene coma: listo
    if "," in s:
        return s

    # Tiene punto: puede ser decimal real o .0 de pandas
    if "." in s:
        partes = s.split(".")
        decimal = partes[1].rstrip("0")
        if not decimal:
            # Es X.0 o X.000 → tratar como entero
            s = partes[0]
        else:
            # Decimal real: reemplazar punto por coma
            return s.replace(".", ",")

    # Entero puro: insertar coma en posicion_coma
    negativo = s.startswith("-")
    digitos  = s[1:] if negativo else s

    if not re.match(r'^\d+$', digitos):
        return s

    if len(digitos) <= posicion_coma:
        return s

    formateado = digitos[:posicion_coma] + "," + digitos[posicion_coma:]
    return ("-" + formateado) if negativo else formateado


def _ids_solo_admin_general(u):
    """Si TODOS los contratos asignados al usuario son Administración General,
    devuelve sus ids; si no (o no tiene asignados), None."""
    from app.routes.horas_extras import _es_admin_general
    nombres = [uc.contrato for uc in UserContrato.query.filter_by(user_id=u.id).all()]
    if not nombres or not all(_es_admin_general(n) for n in nombres):
        return None
    return [c.id for c in Contrato.query.filter(Contrato.contrato.in_(nombres)).all()]


def _kpi_tiles_he(contrato_ids, mes_ini, hoy):
    """Tarjetas de inicio solo de horas extras (usuarios de Administración General)."""
    from sqlalchemy import case
    from app.models.hora_extra import HoraExtra as _HE
    from app.models.he_corte import HeCorte
    # Usar el rango del corte ABIERTO más reciente; si no hay, usar el mes calendario
    corte_abierto = (HeCorte.query
                     .filter(HeCorte.estado == "ABIERTO")
                     .order_by(HeCorte.fecha_inicio.desc())
                     .first())
    fecha_desde = corte_abierto.fecha_inicio if corte_abierto else mes_ini
    fecha_hasta = corte_abierto.fecha_fin if corte_abierto else hoy
    reportadas, aprobadas, pendientes = db.session.query(
        db.func.coalesce(db.func.sum(_HE.horas_reportadas), 0),
        db.func.coalesce(db.func.sum(case((_HE.estado.in_(["CONFORME", "DESCONTADA"]), _HE.horas_autorizadas), else_=0)), 0),
        db.func.coalesce(db.func.sum(case((_HE.estado == "PENDIENTE", _HE.horas_reportadas), else_=0)), 0),
    ).filter(
        _HE.contrato_id.in_(contrato_ids),
        _HE.fecha_labor >= fecha_desde, _HE.fecha_labor <= fecha_hasta,
    ).one()
    return [
        {"icon":"bi-clock-history","bg":"#EDE9FE","color":"#7C3AED","label":"HE reportadas","value":round(float(reportadas),1),"sub":"horas reportadas en el corte"},
        {"icon":"bi-check-circle-fill","bg":"#DCFCE7","color":"#16A34A","label":"HE aprobadas","value":round(float(aprobadas),1),"sub":"horas aprobadas por NEO en el corte"},
        {"icon":"bi-hourglass-split","bg":"#FEF3C7","color":"#D97706","label":"HE pendientes","value":round(float(pendientes),1),"sub":"horas por validar NEO"},
    ]


# =====================================
# DASHBOARD COORDINADOR
# =====================================

@coordinador.route("/coordinador")
@login_required
def dashboard_coordinador():
    u = current_user
    rol = u.rol.lower()
    if rol not in ("coordinador", "admin"):
        # Redirigir al home correcto en vez de 403
        destinos = {
            "neo": "neo.home_neo", "gerente": "dashboard.dashboards_hub",
            "supervisor": "coordinador.dashboard_supervisor",
            "director": "dashboard.director", "admin": "admin_bp.dashboard",
        }
        return redirect(url_for(destinos.get(rol, "neo.home_otros")))
    es_admin = rol == "admin"
    dash = es_admin or u.acceso_dashboard
    groups = []
    # Administración General no maneja reportes operacionales: solo horas extras
    ids_admin_gral = None if es_admin else _ids_solo_admin_general(u)

    rep_items = []
    if (es_admin or u.tiene_permiso("neo_reportes")) and ids_admin_gral is None:
        rep_items.append({"label": "Panel de Reportes NEO", "icon": "bi-clipboard-data-fill", "url": url_for("coordinador.panel_reportes"),
                           "desc": "Valide y gestione reportes operacionales"})
        rep_items.append({"label": "Distribución Operativa", "icon": "bi-diagram-3-fill", "url": url_for("coordinador.distribucion_operativa"),
                           "desc": "Recursos, cuadrillas y órdenes de trabajo"})
    if rep_items:
        groups.append({"name": "Reportar y Operación", "icon": "bi-broadcast-pin", "tint": "#0891B2", "links": rep_items})

    he_items = []
    # Coordinadores siempre pueden ingresar/validar HE — es parte central de su rol
    he_items.append({"label": "Registro / Validación", "icon": "bi-pencil-square", "url": "/horas-extras",
                      "desc": "Ingreso y validación de horas extras"})
    if es_admin or u.tiene_permiso("dashboard_he") or dash:
        he_items.append({"label": "Dashboard HE", "icon": "bi-bar-chart-line-fill", "url": url_for("he_bp.he_dashboard"),
                          "desc": "KPIs, tipos de HE, límite legal y valor de nómina"})
    groups.append({"name": "Horas Extras", "icon": "bi-clock-history", "tint": "#8B5CF6", "links": he_items})

    seg_items = []
    if u.tiene_permiso("bi_seguimiento"):
        seg_items.append({"label": "Archivo de Seguimiento", "icon": "bi-folder2-open", "url": url_for("coordinador.bi_seguimiento"),
                           "desc": "Informe operacional de seguimiento (Power BI)"})
    if u.tiene_permiso("bi_inspecciones"):
        seg_items.append({"label": "Inspecciones", "icon": "bi-search",
                           "url": "https://app.powerbi.com/view?r=eyJrIjoiYWYwYmRhZWQtOWYzNC00OWYxLWJkM2MtZGU5ZTk5MDU4ZTMxIiwidCI6ImU1NjkzYWJkLWViMTEtNDk5Mi05OGE5LThhNjRhODJkNTRhYiJ9",
                           "ext": True, "desc": "Indicador de inspecciones (Power BI)"})
    if u.tiene_permiso("preoperacionales") or u.tiene_permiso("preoperacionales_dashboard") or dash:
        seg_items.append({"label": "Preoperacionales", "icon": "bi-clipboard-check-fill", "url": url_for("coordinador.preoperacionales"),
                           "desc": "Cumplimiento, estado de vehículos y placas"})
    if es_admin or u.tiene_permiso("semaforo"):
        seg_items.append({"label": "Semáforo (calificar)", "icon": "bi-stoplights-fill",
                           "url": url_for("admin_bp.semaforo"),
                           "desc": "Registra calificaciones de actividades por contrato"})
    if u.tiene_permiso("semaforo_dashboard"):
        seg_items.append({"label": "Semáforo Dashboard", "icon": "bi-bar-chart-steps",
                           "url": url_for("coordinador.semaforo_dashboard"),
                           "desc": "Visualiza el estado del semáforo sin calificar"})
    if seg_items:
        groups.append({"name": "Seguimiento y Calidad", "icon": "bi-clipboard2-data", "tint": "#16A34A", "links": seg_items})

    comp_items = []
    if es_admin or u.tiene_permiso("compromisos_reuniones"):
        comp_items.append({"label": "Reuniones", "icon": "bi-calendar3", "url": url_for("compromisos.reuniones"),
                            "desc": "Programación de reuniones por contrato"})
    if es_admin or u.tiene_permiso("compromisos_checklist"):
        comp_items.append({"label": "Checklist", "icon": "bi-list-check", "url": url_for("compromisos.checklist"),
                            "desc": "Checklist de reuniones realizadas"})
    if es_admin or u.tiene_permiso("compromisos_agenda"):
        comp_items.append({"label": "Agenda", "icon": "bi-journal-check", "url": url_for("compromisos.lista"),
                            "desc": "Compromisos pendientes y atrasados"})
    if comp_items:
        groups.append({"name": "Compromisos", "icon": "bi-calendar-check", "tint": "#D97706", "links": comp_items})

    if es_admin or u.tiene_permiso("indicadores") or dash:
        groups.append({"name": "Indicadores", "icon": "bi-speedometer2", "tint": "#0891B2", "links": [
            {"label": "Indicadores Gerenciales", "icon": "bi-speedometer2", "url": url_for("dashboard.indicadores"),
             "desc": "KPIs gerenciales de reportes, horas extras y compromisos"},
        ]})

    if es_admin or u.tiene_permiso("gps"):
        groups.append({
            "name": "GPS", "icon": "bi-geo-alt-fill", "tint": "#DC2626",
            "links": [
                {"label": "Rastrear", "icon": "bi-map", "url": "https://plataforma.sistemagps.online/ui/map/objects",
                 "ext": True, "desc": "Mapa de vehículos en vivo"},
            ],
        })

    if es_admin or u.tiene_permiso("excesos.ver"):
        exc_links_c = [{"label": "Excesos registrados", "icon": "bi-speedometer",
                        "url": url_for("excesos.lista"), "desc": "Listado y seguimiento de excesos de velocidad"}]
        if es_admin or u.tiene_permiso("excesos.reportar"):
            exc_links_c.append({"label": "Reportar exceso", "icon": "bi-plus-circle-fill",
                                 "url": url_for("excesos.nuevo"), "desc": "Registrar nuevo evento de exceso"})
        groups.append({"name": "Control de Excesos de Velocidad", "icon": "bi-speedometer2", "tint": "#991b1b", "links": exc_links_c})

    from datetime import date as _date, datetime as _dt
    from app.models.hora_extra import HoraExtra as _HE
    from app.models.compromiso import Compromiso as _Comp
    hoy = _date.today()
    mes_ini = hoy.replace(day=1)
    hora_real = _dt.now().hour
    greeting = "Buenos días" if hora_real < 12 else ("Buenas tardes" if hora_real < 18 else "Buenas noches")
    today_str = hoy.strftime("%A, %d de %B de %Y").capitalize()
    if ids_admin_gral is not None:
        kpi_tiles = _kpi_tiles_he(ids_admin_gral, mes_ini, hoy)
    else:
        he_mes_raw = db.session.query(db.func.sum(_HE.horas_reportadas)).filter(_HE.fecha_labor >= mes_ini, _HE.fecha_labor <= hoy).scalar()
        kpi_tiles = [
            {"icon":"bi-clipboard-data-fill","bg":"#E0F2FE","color":"#0369a1","label":"Reportes hoy","value":ReporteOperacional.query.filter(ReporteOperacional.fecha_reporte==hoy).count(),"sub":"registrados hoy"},
            {"icon":"bi-hourglass-split","bg":"#FEF3C7","color":"#D97706","label":"Por validar","value":ReporteOperacional.query.filter(ReporteOperacional.estado=="Abierto").count(),"sub":"reportes pendientes"},
            {"icon":"bi-clock-history","bg":"#EDE9FE","color":"#7C3AED","label":"HE del mes","value":round(he_mes_raw or 0,1),"sub":"horas extras registradas"},
            {"icon":"bi-journal-check","bg":"#DCFCE7","color":"#16A34A","label":"Compromisos","value":_Comp.query.filter(_Comp.estado.in_(["Pendiente","Reprogramado"])).count(),"sub":"pendientes / vencidos"},
        ]
    return render_template(
        "shared/home_universal.html",
        page_title="Panel de Gestión",
        home_url=url_for("coordinador.dashboard_coordinador"),
        role_sub="Coordinación Operativa",
        welcome_sub="Panel de coordinación y gestión operativa",
        greeting=greeting,
        today_str=today_str,
        groups=groups,
        kpi_tiles=kpi_tiles,
    )


@coordinador.route("/supervisor")
@login_required
def dashboard_supervisor():
    """Panel de inicio para usuarios con rol supervisor."""
    u = current_user
    rol = u.rol.lower()
    if rol not in ("supervisor", "admin"):
        destinos = {
            "neo": "neo.home_neo", "gerente": "dashboard.dashboards_hub",
            "coordinador": "coordinador.dashboard_coordinador",
            "director": "dashboard.director", "admin": "admin_bp.dashboard",
        }
        return redirect(url_for(destinos.get(rol, "neo.home_otros")))
    groups = []
    # Administración General no maneja reportes operacionales: solo horas extras
    ids_admin_gral = None if rol == "admin" else _ids_solo_admin_general(u)

    rep_items = []
    if u.tiene_permiso("neo_reportes") and ids_admin_gral is None:
        rep_items.append({"label": "Validar Reportes NEO", "icon": "bi-patch-check-fill", "url": url_for("coordinador.panel_reportes"),
                           "desc": "Revisar y calificar reportes operacionales del equipo"})
    if rep_items:
        groups.append({"name": "Reportar y Operación", "icon": "bi-broadcast-pin", "tint": "#0891B2", "links": rep_items})

    # Supervisores siempre pueden ingresar HE — es parte de su rol
    he_items_s = [{"label": "Registro / Validación", "icon": "bi-pencil-square", "url": url_for("he_bp.he_hub"),
                   "desc": "Ingreso y validación de horas extras"}]
    if u.tiene_permiso("dashboard_he"):
        he_items_s.append({"label": "Dashboard HE", "icon": "bi-bar-chart-line-fill", "url": url_for("he_bp.he_dashboard"),
                            "desc": "KPIs, tipos de HE, límite legal y valor de nómina"})
    groups.append({"name": "Horas Extras", "icon": "bi-clock-history", "tint": "#8B5CF6", "links": he_items_s})

    seg_items = []
    if u.tiene_permiso("bi_seguimiento"):
        seg_items.append({"label": "Archivo de Seguimiento", "icon": "bi-folder2-open", "url": url_for("coordinador.bi_seguimiento"),
                           "desc": "Informe operacional de seguimiento (Power BI)"})
    if u.tiene_permiso("bi_inspecciones"):
        seg_items.append({"label": "Inspecciones", "icon": "bi-search",
                           "url": "https://app.powerbi.com/view?r=eyJrIjoiYWYwYmRhZWQtOWYzNC00OWYxLWJkM2MtZGU5ZTk5MDU4ZTMxIiwidCI6ImU1NjkzYWJkLWViMTEtNDk5Mi05OGE5LThhNjRhODJkNTRhYiJ9",
                           "ext": True, "desc": "Indicador de inspecciones (Power BI)"})
    if u.tiene_permiso("preoperacionales") or u.tiene_permiso("preoperacionales_dashboard"):
        seg_items.append({"label": "Preoperacionales", "icon": "bi-clipboard-check-fill", "url": url_for("coordinador.preoperacionales"),
                           "desc": "Cumplimiento, estado de vehículos y placas"})
    if u.tiene_permiso("semaforo"):
        seg_items.append({"label": "Semáforo (calificar)", "icon": "bi-stoplights-fill",
                           "url": url_for("admin_bp.semaforo"),
                           "desc": "Registra calificaciones de actividades por contrato"})
    if u.tiene_permiso("semaforo_dashboard"):
        seg_items.append({"label": "Semáforo Dashboard", "icon": "bi-bar-chart-steps",
                           "url": url_for("coordinador.semaforo_dashboard"),
                           "desc": "Visualiza el estado del semáforo sin calificar"})
    if seg_items:
        groups.append({"name": "Seguimiento y Calidad", "icon": "bi-clipboard2-data", "tint": "#16A34A", "links": seg_items})

    if u.tiene_permiso("indicadores"):
        groups.append({"name": "Indicadores", "icon": "bi-speedometer2", "tint": "#0891B2", "links": [
            {"label": "Indicadores Gerenciales", "icon": "bi-speedometer2", "url": url_for("dashboard.indicadores"),
             "desc": "KPIs en tiempo real: reportes, horas extras y compromisos"},
        ]})

    comp_items_s = []
    if u.tiene_permiso("compromisos_reuniones"):
        comp_items_s.append({"label": "Reuniones", "icon": "bi-calendar3", "url": url_for("compromisos.reuniones"),
                              "desc": "Programación de reuniones por contrato"})
    if u.tiene_permiso("compromisos_checklist"):
        comp_items_s.append({"label": "Checklist", "icon": "bi-list-check", "url": url_for("compromisos.checklist"),
                              "desc": "Checklist de reuniones realizadas"})
    if u.tiene_permiso("compromisos_agenda"):
        comp_items_s.append({"label": "Agenda", "icon": "bi-journal-check", "url": url_for("compromisos.lista"),
                              "desc": "Compromisos pendientes y atrasados"})
    if comp_items_s:
        groups.append({"name": "Compromisos", "icon": "bi-calendar-check", "tint": "#D97706", "links": comp_items_s})

    if u.tiene_permiso("gps"):
        groups.append({
            "name": "GPS", "icon": "bi-geo-alt-fill", "tint": "#DC2626",
            "links": [
                {"label": "Rastrear", "icon": "bi-map", "url": "https://plataforma.sistemagps.online/ui/map/objects",
                 "ext": True, "desc": "Mapa de vehículos en vivo"},
            ],
        })

    if u.tiene_permiso("excesos.ver"):
        exc_links_s = [{"label": "Excesos registrados", "icon": "bi-speedometer",
                        "url": url_for("excesos.lista"), "desc": "Listado y seguimiento de excesos de velocidad"}]
        if u.tiene_permiso("excesos.reportar"):
            exc_links_s.append({"label": "Reportar exceso", "icon": "bi-plus-circle-fill",
                                 "url": url_for("excesos.nuevo"), "desc": "Registrar nuevo evento de exceso"})
        groups.append({"name": "Control de Excesos de Velocidad", "icon": "bi-speedometer2", "tint": "#991b1b", "links": exc_links_s})

    from datetime import date as _date, datetime as _dt
    from app.models.hora_extra import HoraExtra as _HE
    from app.models.compromiso import Compromiso as _Comp
    hoy = _date.today()
    mes_ini = hoy.replace(day=1)
    hora_real = _dt.now().hour
    greeting = "Buenos días" if hora_real < 12 else ("Buenas tardes" if hora_real < 18 else "Buenas noches")
    today_str = hoy.strftime("%A, %d de %B de %Y").capitalize()
    if ids_admin_gral is not None:
        kpi_tiles = _kpi_tiles_he(ids_admin_gral, mes_ini, hoy)
    else:
        he_mes_raw = db.session.query(db.func.sum(_HE.horas_reportadas)).filter(_HE.fecha_labor >= mes_ini, _HE.fecha_labor <= hoy).scalar()
        kpi_tiles = [
            {"icon":"bi-clipboard-data-fill","bg":"#E0F2FE","color":"#0369a1","label":"Reportes hoy","value":ReporteOperacional.query.filter(ReporteOperacional.fecha_reporte==hoy).count(),"sub":"registrados hoy"},
            {"icon":"bi-hourglass-split","bg":"#FEF3C7","color":"#D97706","label":"Por validar","value":ReporteOperacional.query.filter(ReporteOperacional.estado=="Abierto").count(),"sub":"reportes pendientes"},
            {"icon":"bi-clock-history","bg":"#EDE9FE","color":"#7C3AED","label":"HE del mes","value":round(he_mes_raw or 0,1),"sub":"horas extras registradas"},
            {"icon":"bi-journal-check","bg":"#DCFCE7","color":"#16A34A","label":"Compromisos","value":_Comp.query.filter(_Comp.estado.in_(["Pendiente","Reprogramado"])).count(),"sub":"pendientes / vencidos"},
        ]
    return render_template(
        "shared/home_universal.html",
        page_title="Panel Supervisor",
        home_url=url_for("coordinador.dashboard_supervisor"),
        role_sub="Supervisión Operativa",
        welcome_sub="Panel de inicio del rol supervisor",
        greeting=greeting,
        today_str=today_str,
        groups=groups,
        kpi_tiles=kpi_tiles,
    )


# =====================================
# PANEL REPORTES
# =====================================

ESTADOS_CONFORMIDAD = [
    "Conforme",
    "No conforme",
]

_PARAMETROS_COOR_SEED = [
    "Operativo",
    "Seguridad",
    "Calidad de servicio",
    "Eficiencia",
    "Conducta",
    "Otro",
]

_EXT_COOR = {"jpg", "jpeg", "png", "webp", "gif"}
_MAX_MB   = 10


def _ext_ok_coor(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in _EXT_COOR


@coordinador.route("/coordinador/PanelReportes")
@coordinador.route("/coordinador/panelReportes")
@login_required
def panel_reportes():
    u = current_user
    _roles_validos = ("coordinador", "supervisor", "admin", "director")
    if u.rol.lower() not in _roles_validos and not u.tiene_permiso("neo_reportes"):
        abort(403)

    _uc = UserContrato.query.filter_by(user_id=current_user.id).all()
    if _uc:
        _nombres_uc = [uc.contrato for uc in _uc]
        lista_contratos = [c.contrato for c in
                           Contrato.query.filter(Contrato.contrato.in_(_nombres_uc),
                                                 Contrato.activo == True).all()]
    else:
        lista_contratos = [c.contrato for c in Contrato.query.filter_by(
            coordinador=current_user.nombre_completo, activo=True
        ).all()]

    contrato_filtro    = request.args.get("contrato",       "").strip()
    fecha_ini_str      = request.args.get("fecha_ini",      "").strip()
    fecha_fin_str      = request.args.get("fecha_fin",      "").strip()
    fcrea_ini_str      = request.args.get("fcrea_ini",      "").strip()
    fcrea_fin_str      = request.args.get("fcrea_fin",      "").strip()
    recursos_filtro    = request.args.getlist("recurso")   # multi-select
    recursos_filtro    = [r.strip() for r in recursos_filtro if r.strip()]
    cuadrillas_filtro  = [v.strip() for v in request.args.getlist("tipo_cuadrilla") if v.strip()]

    query = ReporteOperacional.query
    if lista_contratos:
        query = query.filter(ReporteOperacional.contrato.in_(lista_contratos))

    if contrato_filtro and contrato_filtro in lista_contratos:
        query = query.filter(ReporteOperacional.contrato == contrato_filtro)

    if fecha_ini_str:
        try:
            fi = datetime.strptime(fecha_ini_str, "%Y-%m-%d").date()
            query = query.filter(ReporteOperacional.fecha_reporte >= fi)
        except ValueError:
            pass

    if fecha_fin_str:
        try:
            ff = datetime.strptime(fecha_fin_str, "%Y-%m-%d").date()
            query = query.filter(ReporteOperacional.fecha_reporte <= ff)
        except ValueError:
            pass

    if fcrea_ini_str:
        try:
            fci = datetime.strptime(fcrea_ini_str, "%Y-%m-%d")
            query = query.filter(ReporteOperacional.fecha_creado >= fci)
        except ValueError:
            pass

    if fcrea_fin_str:
        try:
            fcf = datetime.strptime(fcrea_fin_str, "%Y-%m-%d")
            from datetime import timedelta
            query = query.filter(ReporteOperacional.fecha_creado < fcf + timedelta(days=1))
        except ValueError:
            pass

    if recursos_filtro:
        query = query.filter(ReporteOperacional.recurso.in_(recursos_filtro))
    if cuadrillas_filtro:
        query = query.filter(ReporteOperacional.tipo_cuadrilla.in_(cuadrillas_filtro))

    # Recursos y cuadrillas distintos del coordinador (para los selects del filtro)
    opciones_disp = (
        db.session.query(ReporteOperacional.recurso, ReporteOperacional.tipo_cuadrilla)
        .filter(ReporteOperacional.contrato.in_(lista_contratos))
        .distinct()
        .all()
    )
    lista_recursos   = sorted({r[0] for r in opciones_disp if r[0]})
    lista_cuadrillas = sorted({r[1] for r in opciones_disp if r[1]})

    reportes = query.order_by(ReporteOperacional.fecha_creado.desc()).all()

    # Exportar Excel
    if request.args.get("exportar") == "excel":
        import io, openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Reportes NEO"
        headers = ["Fecha Reporte", "Fecha Creado", "Contrato", "Recurso",
                   "Tipo Incidencia", "Acción a Tomar", "Impacto", "Estado",
                   "Revisado en Reunión", "Revisado Por", "Fecha Revisión"]
        ws.append(headers)
        hdr_fill = PatternFill("solid", fgColor="0D3B3E")
        hdr_font = Font(bold=True, color="FFFFFF")
        for cell in ws[1]:
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal="center")
        for r in reportes:
            ws.append([
                r.fecha_reporte.strftime("%d/%m/%Y") if r.fecha_reporte else "",
                r.fecha_creado.strftime("%d/%m/%Y %H:%M") if r.fecha_creado else "",
                r.contrato or "",
                r.recurso or "",
                r.tipo_incidencia or "",
                r.accion_a_tomar or "",
                r.impacto or "",
                r.conformidad_neo or r.estado or "",
                "Sí" if getattr(r, "revisado_reunion", False) else "No",
                getattr(r, "revisado_reunion_por", "") or "",
                getattr(r, "fecha_revision_reunion", None) and r.fecha_revision_reunion.strftime("%d/%m/%Y %H:%M") or "",
            ])
        for col in ws.columns:
            ws.column_dimensions[col[0].column_letter].width = max(len(str(c.value or "")) for c in col) + 4
        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        from flask import send_file
        return send_file(buf, download_name="reportes_neo.xlsx",
                         as_attachment=True, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    kpis = {
        "total":        len(reportes),
        "pendientes":   sum(1 for r in reportes if r.conformidad_neo not in ("Conforme", "No conforme", "Conciliado") and r.estado != "Respondido"),
        "no_conformes": sum(1 for r in reportes if r.conformidad_neo == "No conforme"),
        "conciliados":  sum(1 for r in reportes if r.conformidad_neo == "Conciliado"),
        "conformes":    sum(1 for r in reportes if r.conformidad_neo == "Conforme"),
    }

    return render_template(
        "coordinador/panel_reportes.html",
        reportes             = reportes,
        kpis                 = kpis,
        lista_contratos      = lista_contratos,
        contrato_activo      = contrato_filtro or "todos",
        lista_recursos       = lista_recursos,
        lista_cuadrillas     = lista_cuadrillas,
        filtros = {
            "fecha_ini":   fecha_ini_str,
            "fecha_fin":   fecha_fin_str,
            "fcrea_ini":   fcrea_ini_str,
            "fcrea_fin":   fcrea_fin_str,
            "recursos":    recursos_filtro,
            "contrato":    contrato_filtro,
            "cuadrillas":  cuadrillas_filtro,
        }
    )


# =====================================
# DISTRIBUCION OPERATIVA
# =====================================

@coordinador.route("/coordinador/plan/sincronizar", methods=["POST"])
@login_required
def sincronizar_plan_gps():
    """Sincroniza el plan del día desde GPS Monitor para la fecha solicitada."""
    from app.services.sincronizar_plan import sincronizar_plan
    datos = request.get_json(silent=True) or {}
    from_date = datos.get("desde") or datos.get("fecha") or None
    to_date   = datos.get("hasta") or datos.get("fecha_fin") or from_date
    resultado = sincronizar_plan(from_date, to_date)
    if "error" in resultado:
        return jsonify({"ok": False, "error": resultado["error"]})
    return jsonify({"ok": True, **resultado})


@coordinador.route(
    "/coordinador/distribucion-operativa",
    methods=["GET"]
)
@login_required
def distribucion_operativa():

    from datetime import date as _date

    # Filtros de la URL
    fecha_desde_str = request.args.get("fecha_desde") or ""
    fecha_hasta_str = request.args.get("fecha_hasta") or ""
    contrato_filtro = request.args.get("contrato") or ""

    hoy = _date.today()

    mostrar_todo = request.args.get("todo") == "1"

    if mostrar_todo:
        fecha_desde = fecha_hasta = None
        fecha_desde_str = fecha_hasta_str = ""
    elif fecha_desde_str:
        try:
            fecha_desde = datetime.strptime(fecha_desde_str, "%Y-%m-%d").date()
            fecha_hasta = datetime.strptime(fecha_hasta_str or fecha_desde_str, "%Y-%m-%d").date()
        except ValueError:
            fecha_desde = fecha_hasta = hoy
            fecha_desde_str = fecha_hasta_str = str(hoy)
    else:
        # Sin parámetro: usar última fecha con datos en BD
        ultima = DistribucionOperativa.query.order_by(DistribucionOperativa.fecha.desc()).first()
        fecha_desde = fecha_hasta = (ultima.fecha if ultima else hoy)
        fecha_desde_str = fecha_hasta_str = str(fecha_desde)

    # Contratos del coordinador (objetos completos para obtener nombre y código)
    _uc2 = UserContrato.query.filter_by(user_id=current_user.id).all()
    if _uc2:
        _nombres_uc2 = [uc.contrato for uc in _uc2]
        _contratos_obj = Contrato.query.filter(
            Contrato.contrato.in_(_nombres_uc2), Contrato.activo == True
        ).all()
    else:
        _contratos_obj = Contrato.query.filter_by(
            coordinador=current_user.nombre_completo, activo=True
        ).all()

    lista_contratos = [c.contrato for c in _contratos_obj]
    # Incluir códigos cortos (ej: "021C") para que los registros de GPS Monitor
    # que no resolvieron al nombre completo también aparezcan
    lista_codigos   = [c.codigo for c in _contratos_obj if c.codigo]
    lista_valores   = list(set(lista_contratos + lista_codigos))

    # Consultar solo los registros del coordinador (por sus contratos asignados)
    contrato_filter = DistribucionOperativa.contrato.in_(lista_valores) if lista_valores else False
    if mostrar_todo:
        q = DistribucionOperativa.query.filter(contrato_filter)
    else:
        q = DistribucionOperativa.query.filter(
            DistribucionOperativa.fecha.between(fecha_desde, fecha_hasta),
            contrato_filter
        )
    registros = q.order_by(DistribucionOperativa.fecha.asc(), DistribucionOperativa.id.asc()).all()

    # Lookup personas
    cedulas = list({r.cedula_1 for r in registros if r.cedula_1})
    personas_map = {
        p.Documento: p
        for p in Persona.query.filter(Persona.Documento.in_(cedulas)).all()
    } if cedulas else {}

    datos_tabla = []
    for r in registros:
        persona = personas_map.get(r.cedula_1)
        datos_tabla.append({
            "id":               r.id,
            "fecha":            str(r.fecha),
            "contrato":         r.contrato,
            "recurso":          r.recurso or "",
            "placa":            r.placa or "",
            "orden_trabajo":    r.orden_trabajo or "",
            "tipo_actividad":   r.tipo_actividad or "",
            "tipo_cuadrilla":   r.tipo_cuadrilla or "",
            "cedula_1":         r.cedula_1 or "",
            "nombre_1":         persona.Nombre if persona else "",
            "cargo_1":          persona.Cargo  if persona else "",
            "cedula_2":         r.cedula_2 or "",
            "cedula_3":         r.cedula_3 or "",
            "cedula_4":         r.cedula_4 or "",
            "cedula_5":         r.cedula_5 or "",
            "duracion_actividad": r.duracion_actividad or "",
            "latitud":          r.latitud or "",
            "longitud":         r.longitud or "",
            "observacion":      r.observacion or "",
            "origen":           r.origen or "manual",
        })

    return render_template(
        "coordinador/distribucion_operativa.html",
        datos_tabla=json.dumps(datos_tabla, ensure_ascii=False),
            contratos=json.dumps(sorted(lista_contratos), ensure_ascii=False),
        fecha_desde=fecha_desde_str,
        fecha_hasta=fecha_hasta_str,
        contrato_filtro=contrato_filtro,
    )


# =====================================
# CUADRILLAS POR CONTRATO
# =====================================

@coordinador.route(
    "/coordinador/cuadrillas/<path:contrato>"
)
@login_required
def obtener_cuadrillas(contrato):

    cuadrillas = (
        db.session.query(
            MetaOperativa.Tipo_cuadrilla
        )
        .filter(
            MetaOperativa.contrato == contrato
        )
        .distinct()
        .all()
    )

    return jsonify([
        c[0]
        for c in cuadrillas
    ])    
# =====================================
# META POR CONTRATO Y CUADRILLA
# =====================================

@coordinador.route(
    "/coordinador/meta/<path:contrato>/<path:cuadrilla>"
)
@login_required
def obtener_meta(
    contrato,
    cuadrilla
):

    meta = (
        MetaOperativa.query.filter(
            MetaOperativa.contrato == contrato,
            db.func.lower(db.func.trim(MetaOperativa.Tipo_cuadrilla))
            == cuadrilla.lower().strip()
        ).first()
    )

    if not meta:

        return jsonify({

            "meta": ""

        })

    return jsonify({

        "meta": round(
            meta.Meta_Produccion
        )

    })


# =====================================
# BUSCAR PERSONA
# =====================================

@coordinador.route(
    "/coordinador/buscar-persona/<cedula>"
)
@login_required
def buscar_persona(cedula):

    persona = (
        Persona.query.filter_by(
            Documento=cedula
        ).first()
    )

    if not persona:

        return jsonify({

            "success": False

        })

    return jsonify({

        "success": True,

        "nombre": persona.Nombre,

        "cargo": persona.Cargo,

        "salario": persona.Salario

    })


# =====================================
# CREAR PERSONA
# =====================================

@coordinador.route(
    "/coordinador/crear-persona",
    methods=["POST"]
)
@login_required
def crear_persona():

    try:

        datos = request.get_json()

        documento = str(datos.get("documento", "")).strip()
        nombre    = str(datos.get("nombre",    "")).strip()
        cargo     = str(datos.get("cargo",     "")).strip()
        salario_raw = datos.get("salario")

        if not documento or not nombre or not cargo:
            return jsonify({
                "success": False,
                "mensaje": "Documento, nombre y cargo son obligatorios."
            }), 400

        existe = Persona.query.filter_by(
            Documento=documento
        ).first()

        if existe:
            return jsonify({
                "success": False,
                "mensaje": f"La cédula {documento} ya está registrada."
            }), 400

        salario = None
        if salario_raw:
            try:
                salario = float(
                    str(salario_raw)
                    .replace(".", "")
                    .replace(",", ".")
                )
            except Exception:
                pass

        nueva = Persona(
            Documento=documento,
            Nombre=nombre,
            Cargo=cargo,
            Salario=salario
        )

        db.session.add(nueva)
        db.session.commit()

        return jsonify({
            "success": True,
            "mensaje": f"Persona '{nombre}' creada correctamente.",
            "nombre":  nombre,
            "cargo":   cargo
        })

    except Exception as e:

        db.session.rollback()

        return jsonify({
            "success": False,
            "mensaje": str(e)
        }), 500


# =====================================
# DETALLE + RESPUESTA
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>")
@login_required
def detalle_reporte(id):
    _roles_validos = ("coordinador", "supervisor", "admin", "director")
    if current_user.rol.lower() not in _roles_validos and not current_user.tiene_permiso("neo_reportes"):
        abort(403)

    reporte = ReporteOperacional.query.get_or_404(id)

    acciones_db    = [a.accion for a in AccionTomar.query.order_by(AccionTomar.accion).all()]
    parametros_db  = [p.parametro for p in ParametroCoor.query.order_by(ParametroCoor.parametro).all()]

    # Nombre completo del usuario que reportó
    reportador = User.query.filter_by(username=reporte.reportado_por).first()
    nombre_reportado = reportador.nombre_completo.title() if reportador else reporte.reportado_por

    return render_template(
        "coordinador/detalle_reporte.html",
        reporte             = reporte,
        estados_conformidad = ESTADOS_CONFORMIDAD,
        acciones_tomar      = acciones_db,
        parametros_coor     = parametros_db,
        nombre_reportado    = nombre_reportado,
    )


# =====================================
# GUARDAR RESPUESTA
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>/responder", methods=["POST"])
@login_required
def responder_reporte(id):
    _roles_validos = ("coordinador", "supervisor", "admin", "director")
    if current_user.rol.lower() not in _roles_validos and not current_user.tiene_permiso("neo_reportes"):
        return jsonify({"ok": False, "error": "Sin permiso."}), 403

    reporte = ReporteOperacional.query.get_or_404(id)
    datos   = request.get_json()

    requeridos = {
        "respuesta":          "Respuesta",
        "estado_conformidad": "Estado de conformidad",
        "accion_a_tomar":     "Acción a tomar",
        "evidencia_coor_1":   "Evidencia 1 del coordinador",
    }

    faltantes = [
        label for campo, label in requeridos.items()
        if not datos.get(campo)
    ]

    if faltantes:
        return jsonify({
            "success": False,
            "mensaje": "Campos requeridos: " + ", ".join(faltantes)
        }), 400

    reporte.respuesta            = datos["respuesta"]
    reporte.parametro_coordinador = datos.get("parametro_coordinador") or None
    reporte.evidencia_coor_1     = datos["evidencia_coor_1"]
    reporte.evidencia_coor_2     = datos.get("evidencia_coor_2") or None
    reporte.estado_conformidad   = datos["estado_conformidad"]
    reporte.accion_a_tomar       = datos["accion_a_tomar"]
    reporte.respondido_por       = current_user.nombre_completo
    reporte.fecha_respuesta      = datetime.now()
    reporte.estado               = "Respondido"

    try:
        db.session.commit()
        # Notificar al NEO que reportó
        crear_notificacion(reporte.reportado_por, "reporte_respondido", reporte)
        db.session.commit()
        return jsonify({
            "success": True,
            "mensaje": f"Reporte #{reporte.id} respondido correctamente."
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "mensaje": str(e)}), 500


# =====================================
# EDITAR RESPUESTA (una sola vez)
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>/editar-respuesta", methods=["POST"])
@login_required
def editar_respuesta(id):

    reporte = ReporteOperacional.query.get_or_404(id)

    if reporte.respondido_por != current_user.nombre_completo:
        abort(403)

    if reporte.estado == "Cerrado":
        return jsonify({
            "success": False,
            "mensaje": "Este reporte fue cerrado tras la apelación y ya no admite cambios."
        }), 400

    if reporte.estado != "Respondido":
        return jsonify({
            "success": False,
            "mensaje": "El reporte aún no tiene una respuesta guardada."
        }), 400

    if reporte.respuesta_editada:
        return jsonify({
            "success": False,
            "mensaje": "La respuesta ya fue editada una vez y no admite una segunda edición."
        }), 400

    datos = request.get_json()

    requeridos = {
        "respuesta":          "Respuesta",
        "estado_conformidad": "Estado de conformidad",
        "accion_a_tomar":     "Acción a tomar",
        "evidencia_coor_1":   "Evidencia 1 del coordinador",
    }

    faltantes = [
        label for campo, label in requeridos.items()
        if not datos.get(campo)
    ]

    if faltantes:
        return jsonify({
            "success": False,
            "mensaje": "Campos requeridos: " + ", ".join(faltantes)
        }), 400

    reporte.respuesta             = datos["respuesta"]
    reporte.parametro_coordinador = datos.get("parametro_coordinador") or None
    reporte.evidencia_coor_1      = datos["evidencia_coor_1"]
    reporte.evidencia_coor_2      = datos.get("evidencia_coor_2") or None
    reporte.estado_conformidad    = datos["estado_conformidad"]
    reporte.accion_a_tomar        = datos["accion_a_tomar"]

    reporte.respuesta_editada       = True
    reporte.respuesta_editada_por   = current_user.nombre_completo
    reporte.fecha_edicion_respuesta = datetime.now()

    try:
        db.session.commit()
        return jsonify({
            "success": True,
            "mensaje": f"Respuesta del reporte #{reporte.id} corregida correctamente."
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "mensaje": str(e)}), 500


# =====================================
# APELAR NO CONFORMIDAD (cierra el reporte)
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>/apelar", methods=["POST"])
@login_required
def apelar_no_conformidad(id):

    reporte = ReporteOperacional.query.get_or_404(id)

    if reporte.respondido_por != current_user.nombre_completo:
        abort(403)

    if reporte.estado == "Cerrado":
        return jsonify({
            "success": False,
            "mensaje": "Este reporte ya fue cerrado."
        }), 400

    if reporte.conformidad_neo not in ("No conforme", "Conciliado"):
        return jsonify({
            "success": False,
            "mensaje": "Solo se puede apelar cuando NEO calificó el reporte como No conforme o Conciliado."
        }), 400

    datos = request.get_json(silent=True) or {}
    texto = (datos.get("apelacion") or "").strip()

    if not texto:
        return jsonify({
            "success": False,
            "mensaje": "Escriba el motivo de la apelación."
        }), 400

    reporte.apelacion_no_conformidad = texto
    reporte.apelado_por              = current_user.nombre_completo
    reporte.fecha_apelacion          = datetime.now()
    reporte.estado                   = "Cerrado"

    try:
        db.session.commit()
        crear_notificacion(reporte.reportado_por, "apelacion", reporte)
        db.session.commit()
        return jsonify({
            "success": True,
            "mensaje": f"Apelación registrada. El reporte #{reporte.id} ha sido cerrado."
        })
    except Exception as e:
        db.session.rollback()
        return jsonify({"success": False, "mensaje": str(e)}), 500


# =====================================
# SUBIR EVIDENCIA COORDINADOR
# =====================================

@coordinador.route("/coordinador/subir-evidencia-coor", methods=["POST"])
@login_required
def subir_evidencia_coor():

    archivo = request.files.get("archivo")

    if not archivo or not archivo.filename:
        return jsonify({"success": False, "mensaje": "No se recibió archivo."}), 400

    if not _ext_ok_coor(archivo.filename):
        return jsonify({
            "success": False,
            "mensaje": "Tipo no permitido. Use JPG, PNG o WEBP."
        }), 400

    archivo.seek(0, 2)
    if archivo.tell() / (1024 * 1024) > _MAX_MB:
        return jsonify({"success": False, "mensaje": f"Supera {_MAX_MB} MB."}), 400
    archivo.seek(0)

    ahora  = datetime.now()
    anio   = str(ahora.year)
    mes    = str(ahora.month).zfill(2)
    ext    = secure_filename(archivo.filename).rsplit(".", 1)[1].lower()
    nombre = f"{ahora.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{ext}"

    directorio = os.path.join(
        current_app.root_path, "uploads", "evidencias_coor", anio, mes
    )
    os.makedirs(directorio, exist_ok=True)
    archivo.save(os.path.join(directorio, nombre))

    ruta = f"uploads/evidencias_coor/{anio}/{mes}/{nombre}"

    return jsonify({
        "success": True,
        "ruta":    ruta,
        "url":     f"/coordinador/evidencia-coor/{ruta}"
    })


# =====================================
# GUARDAR CONSILIACIÓN (obs + imagen opcional)
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>/consiliacion", methods=["POST"])
@login_required
def guardar_consiliacion(id):
    reporte = ReporteOperacional.query.get_or_404(id)

    if reporte.conformidad_neo != "Conciliado":
        return jsonify({"ok": False, "error": "El reporte no está en estado Conciliado"}), 400

    obs    = request.form.get("obs_consiliacion", "").strip()
    imagen = request.files.get("imagen")

    reporte.obs_consiliacion = obs or reporte.obs_consiliacion

    if imagen and imagen.filename:
        if _ext_ok_coor(imagen.filename):
            ahora  = datetime.now()
            anio   = str(ahora.year)
            mes    = str(ahora.month).zfill(2)
            ext    = secure_filename(imagen.filename).rsplit(".", 1)[1].lower()
            nombre = f"cons_{ahora.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}.{ext}"
            directorio = os.path.join(
                current_app.root_path, "uploads", "evidencias_coor", anio, mes
            )
            os.makedirs(directorio, exist_ok=True)
            imagen.save(os.path.join(directorio, nombre))
            reporte.evidencia_consiliacion = f"uploads/evidencias_coor/{anio}/{mes}/{nombre}"

    db.session.commit()
    return jsonify({"ok": True})


# =====================================
# SERVIR IMAGEN COORDINADOR
# =====================================

@coordinador.route("/coordinador/reporte/<int:id>/marcar-reunion", methods=["POST"])
@login_required
def marcar_revision_reunion(id):
    rol = current_user.rol.lower()
    if rol not in ("admin", "coordinador", "supervisor", "director", "neo"):
        return jsonify({"ok": False, "msg": "Sin permiso"}), 403
    r = ReporteOperacional.query.get_or_404(id)
    r.revisado_reunion = not r.revisado_reunion
    if r.revisado_reunion:
        r.revisado_reunion_por = current_user.username
        r.fecha_revision_reunion = datetime.now()
    else:
        r.revisado_reunion_por = None
        r.fecha_revision_reunion = None
    db.session.commit()
    return jsonify({"ok": True, "revisado": r.revisado_reunion, "por": r.revisado_reunion_por or ""})


@coordinador.route("/coordinador/semaforo-dashboard")
@login_required
def semaforo_dashboard():
    u = current_user
    rol = u.rol.lower()
    if rol not in ("admin", "coordinador", "supervisor", "director", "neo") \
            and not u.tiene_permiso("semaforo") and not u.tiene_permiso("semaforo_dashboard"):
        return redirect(url_for("auth.login"))
    if rol in ("neo", "admin"):
        base_tpl = "neo/navbNeo.html"
    elif rol == "gerente":
        base_tpl = "gerente/navb_gerente.html"
    else:
        base_tpl = "coordinador/navbarcoor.html"
    return render_template("coordinador/semaforo_dashboard.html", base_template=base_tpl)


@coordinador.route("/coordinador/bi-seguimiento")
@coordinador.route("/coordinador/seguimiento/archivo")
@login_required
def bi_seguimiento():
    if not current_user.tiene_permiso("bi_seguimiento"):
        return redirect(url_for("coordinador.dashboard_coordinador"))
    rol = current_user.rol.lower()
    if rol in ("neo", "admin"):
        base_tpl = "neo/navbNeo.html"
    elif rol == "gerente":
        base_tpl = "gerente/navb_gerente.html"
    else:
        base_tpl = "coordinador/navbarcoor.html"
    return render_template("coordinador/bi_seguimiento.html", base_template=base_tpl)


@coordinador.route("/coordinador/seguimiento/inspecciones")
@login_required
def bi_inspecciones():
    if not current_user.tiene_permiso("bi_inspecciones"):
        return redirect(url_for("coordinador.dashboard_coordinador"))
    rol = current_user.rol.lower()
    if rol in ("neo", "admin"):
        base_tpl = "neo/navbNeo.html"
    elif rol == "gerente":
        base_tpl = "gerente/navb_gerente.html"
    else:
        base_tpl = "coordinador/navbarcoor.html"
    return render_template("coordinador/bi_inspecciones.html", base_template=base_tpl)


@coordinador.route("/coordinador/evidencia-coor/<path:ruta>")
@login_required
def ver_evidencia_coor(ruta):

    ruta_abs = os.path.join(current_app.root_path, ruta)
    return send_from_directory(os.path.dirname(ruta_abs), os.path.basename(ruta_abs))


# =====================================
# DISTRIBUCIÓN OPERATIVA — CRUD MANUAL
# =====================================

@coordinador.route("/coordinador/distribucion-operativa/manual", methods=["POST"])
@login_required
def distribucion_manual_crear():
    """Crea un registro manual en distribución operativa."""
    d = request.get_json(silent=True) or {}
    try:
        from datetime import datetime as _dt, time as _time
        def _t(v):
            if not v:
                return None
            try:
                parts = str(v).strip().split(":")
                return _time(int(parts[0]), int(parts[1]))
            except Exception:
                return None

        # Normalizar contrato al nombre completo de display
        _contrato_raw = str(d.get("contrato") or "").strip()
        if _contrato_raw:
            from app.models.contrato import Contrato as _CM
            _cc = (_CM.query.filter_by(contrato=_contrato_raw, activo=True).first()
                   or _CM.query.filter(db.func.lower(_CM.codigo) == _contrato_raw.lower(), _CM.activo == True).first()
                   or _CM.query.filter(_CM.contrato.ilike(f'%({_contrato_raw})%'), _CM.activo == True).first())
            _contrato_raw = _cc.contrato if _cc else _contrato_raw

        reg = DistribucionOperativa(
            fecha              = _dt.strptime(d["fecha"], "%Y-%m-%d").date() if d.get("fecha") else None,
            contrato           = _contrato_raw or None,
            sede               = str(d.get("sede") or "").strip() or None,
            recurso            = str(d.get("recurso") or "").strip() or None,
            placa              = str(d.get("placa") or "").strip() or None,
            orden_trabajo      = str(d.get("orden_trabajo") or "").strip() or None,
            tipo_actividad     = str(d.get("tipo_actividad") or "").strip() or None,
            tipo_cuadrilla     = str(d.get("tipo_cuadrilla") or "").strip() or None,
            hora_salida_sede   = _t(d.get("hora_salida_sede")),
            hora_llegada_sede  = _t(d.get("hora_llegada_sede")),
            cedula_1           = str(d.get("cedula_1") or "").strip() or None,
            cedula_2           = str(d.get("cedula_2") or "").strip() or None,
            cedula_3           = str(d.get("cedula_3") or "").strip() or None,
            cedula_4           = str(d.get("cedula_4") or "").strip() or None,
            cedula_5           = str(d.get("cedula_5") or "").strip() or None,
            numero_celular     = str(d.get("numero_celular") or "").strip() or None,
            latitud            = str(d.get("latitud") or "").strip() or None,
            longitud           = str(d.get("longitud") or "").strip() or None,
            duracion_actividad = str(d.get("duracion_actividad") or "").strip() or None,
            observacion        = str(d.get("observacion") or "").strip() or None,
            origen             = "manual",
        )
        if not reg.fecha or not reg.contrato or not reg.recurso:
            return jsonify({"ok": False, "msg": "Fecha, contrato y recurso son obligatorios"}), 422
        db.session.add(reg)
        db.session.commit()
        return jsonify({"ok": True, "id": reg.id})
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500


@coordinador.route("/coordinador/distribucion-operativa/manual-lote", methods=["POST"])
@login_required
def distribucion_manual_lote():
    """Crea varios registros manuales desde pegado de Excel (lista de dicts)."""
    from datetime import datetime as _dt, time as _time
    d = request.get_json(silent=True) or {}
    filas = d.get("filas", [])
    if not filas:
        return jsonify({"ok": False, "msg": "Sin filas"}), 422

    def _t(v):
        if not v: return None
        try:
            parts = str(v).strip().split(":")
            return _time(int(parts[0]), int(parts[1]))
        except Exception:
            return None

    def _fecha(v):
        if not v: return None
        for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y"):
            try: return _dt.strptime(str(v).strip(), fmt).date()
            except ValueError: pass
        return None

    insertados = 0
    errores = []
    for i, row in enumerate(filas, 1):
        fecha = _fecha(row.get("fecha"))
        contrato = str(row.get("contrato") or "").strip() or None
        recurso  = str(row.get("recurso")  or "").strip() or None
        if not fecha or not contrato or not recurso:
            errores.append(f"Fila {i}: fecha/contrato/recurso obligatorios")
            continue
        try:
            reg = DistribucionOperativa(
                fecha              = fecha,
                contrato           = contrato,
                sede               = str(row.get("sede") or "").strip() or None,
                recurso            = recurso,
                placa              = str(row.get("placa") or "").strip() or None,
                orden_trabajo      = str(row.get("orden_trabajo") or "").strip() or None,
                tipo_actividad     = str(row.get("tipo_actividad") or "").strip() or None,
                tipo_cuadrilla     = str(row.get("tipo_cuadrilla") or "").strip() or None,
                hora_salida_sede   = _t(row.get("hora_salida_sede")),
                hora_llegada_sede  = _t(row.get("hora_llegada_sede")),
                cedula_1           = str(row.get("cedula_1") or "").strip() or None,
                cedula_2           = str(row.get("cedula_2") or "").strip() or None,
                cedula_3           = str(row.get("cedula_3") or "").strip() or None,
                cedula_4           = str(row.get("cedula_4") or "").strip() or None,
                cedula_5           = str(row.get("cedula_5") or "").strip() or None,
                numero_celular     = str(row.get("numero_celular") or "").strip() or None,
                latitud            = str(row.get("latitud") or "").strip() or None,
                longitud           = str(row.get("longitud") or "").strip() or None,
                duracion_actividad = str(row.get("duracion_actividad") or "").strip() or None,
                observacion        = str(row.get("observacion") or "").strip() or None,
                origen             = "manual",
            )
            db.session.add(reg)
            insertados += 1
        except Exception as e:
            errores.append(f"Fila {i}: {e}")

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500

    return jsonify({"ok": True, "insertados": insertados, "errores": errores})


@coordinador.route("/coordinador/distribucion-operativa/manual/<int:rid>", methods=["DELETE"])
@login_required
def distribucion_manual_eliminar(rid):
    """Elimina un registro manual (solo origen=manual)."""
    reg = DistribucionOperativa.query.get_or_404(rid)
    if reg.origen == "gps_monitor":
        return jsonify({"ok": False, "msg": "No se pueden eliminar registros de GPS Monitor"}), 403
    db.session.delete(reg)
    db.session.commit()
    return jsonify({"ok": True})


@coordinador.route("/coordinador/distribucion-operativa/importar-excel", methods=["POST"])
@login_required
def distribucion_importar_excel():
    """Importa registros desde un Excel con las columnas del modelo."""
    import pandas as pd
    from datetime import datetime as _dt

    f = request.files.get("archivo")
    if not f:
        return jsonify({"ok": False, "msg": "No se recibió archivo"}), 400
    try:
        df = pd.read_excel(f, dtype=str)
        df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]
    except Exception as e:
        return jsonify({"ok": False, "msg": f"Error leyendo Excel: {e}"}), 400

    cols_req = {"fecha", "contrato", "recurso"}
    if not cols_req.issubset(set(df.columns)):
        faltantes = cols_req - set(df.columns)
        return jsonify({"ok": False, "msg": f"Columnas faltantes: {', '.join(faltantes)}"}), 422

    def _s(row, col):
        v = row.get(col, "")
        if v is None or str(v).strip().lower() in ("", "nan", "none"):
            return None
        return str(v).strip()

    def _t(v):
        if not v:
            return None
        try:
            from datetime import time as _time
            parts = str(v).strip().split(":")
            return _time(int(parts[0]), int(parts[1]))
        except Exception:
            return None

    insertados = 0
    errores = []
    for i, row in df.iterrows():
        fila = i + 2
        try:
            fecha_str = _s(row, "fecha")
            if not fecha_str:
                errores.append(f"Fila {fila}: fecha vacía"); continue
            try:
                fecha = _dt.strptime(fecha_str[:10], "%Y-%m-%d").date()
            except Exception:
                try:
                    fecha = _dt.strptime(fecha_str[:10], "%d/%m/%Y").date()
                except Exception:
                    errores.append(f"Fila {fila}: fecha inválida '{fecha_str}'"); continue

            contrato = _s(row, "contrato")
            recurso  = _s(row, "recurso")
            if not contrato or not recurso:
                errores.append(f"Fila {fila}: contrato o recurso vacío"); continue

            db.session.add(DistribucionOperativa(
                fecha              = fecha,
                contrato           = contrato,
                sede               = _s(row, "sede"),
                recurso            = recurso,
                placa              = _s(row, "placa"),
                orden_trabajo      = _s(row, "orden_trabajo"),
                tipo_actividad     = _s(row, "tipo_actividad"),
                tipo_cuadrilla     = _s(row, "tipo_cuadrilla"),
                hora_salida_sede   = _t(_s(row, "hora_salida_sede")),
                hora_llegada_sede  = _t(_s(row, "hora_llegada_sede")),
                cedula_1           = _s(row, "cedula_1"),
                cedula_2           = _s(row, "cedula_2"),
                cedula_3           = _s(row, "cedula_3"),
                cedula_4           = _s(row, "cedula_4"),
                cedula_5           = _s(row, "cedula_5"),
                numero_celular     = _s(row, "numero_celular"),
                duracion_actividad = _s(row, "duracion_actividad"),
                observacion        = _s(row, "observacion"),
                origen             = "manual",
            ))
            insertados += 1
        except Exception as e:
            errores.append(f"Fila {fila}: {e}")

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({"ok": False, "msg": str(e)}), 500

    return jsonify({"ok": True, "insertados": insertados, "errores": errores})


# ============================================================
# PREOPERACIONALES
# ============================================================

@coordinador.route("/coordinador/preoperacionales")
@login_required
def preoperacionales():
    rol = current_user.rol.lower()
    if not (rol == "gerente" or current_user.tiene_permiso("preoperacionales") or current_user.tiene_permiso("preoperacionales_dashboard")):
        destino = "neo.home_neo" if rol == "neo" else "coordinador.dashboard_coordinador"
        return redirect(url_for(destino))
    return render_template("coordinador/preoperacionales.html")


@coordinador.route("/coordinador/preoperacionales/datos")
@login_required
def preoperacionales_datos():
    from app.services.preoperacionales_service import datos_dashboard
    filtros = {
        "sede":     request.args.get("sede") or None,
        "contrato": request.args.get("contrato") or None,
        "fecha":    request.args.get("fecha") or None,
        "tipo":     request.args.get("tipo") or None,
        "año":      request.args.get("año") or None,
        "mes":      request.args.get("mes") or None,
        "estado":   request.args.get("estado") or None,
    }
    return jsonify(datos_dashboard(filtros))


@coordinador.route("/coordinador/preoperacionales/sincronizar", methods=["POST"])
@login_required
def preoperacionales_sincronizar():
    from app.services.preoperacionales_service import sincronizar
    resultado = sincronizar()
    return jsonify(resultado), 200 if resultado["ok"] else 500


@coordinador.route("/coordinador/preoperacionales/placas")
@login_required
def preoperacionales_placas():
    from app.services.preoperacionales_service import obtener_datos
    registros, _ = obtener_datos()

    import re as _re
    _INCUMP_NUMS = {"3", "4", "6", "7"}

    sede         = request.args.get("sede") or None
    contrato     = request.args.get("contrato") or None
    fecha        = request.args.get("fecha") or None
    tipo         = request.args.get("tipo") or None
    estado       = request.args.get("estado") or None
    estado_num   = request.args.get("estado_num") or None
    año          = request.args.get("año") or None
    mes          = request.args.get("mes") or None
    q            = (request.args.get("q") or "").strip().lower()
    solo_sin_gps = request.args.get("sin_gps") == "1"
    incumplimiento = request.args.get("incumplimiento") == "1"

    resultado = registros
    if sede:     resultado = [r for r in resultado if r["sede"] == sede]
    if contrato: resultado = [r for r in resultado if r["contrato"] == contrato]
    if fecha:    resultado = [r for r in resultado if r["fecha_str"] == fecha]
    if tipo:     resultado = [r for r in resultado if r["tipo"] == tipo]
    if estado:   resultado = [r for r in resultado if r["estado"] == estado]
    if año:      resultado = [r for r in resultado if r["fecha"] and str(r["fecha"].year) == año]
    if mes:      resultado = [r for r in resultado if r["mes"] == mes]
    if solo_sin_gps:
        resultado = [r for r in resultado if "sin gps" in r["estado"].lower()]
    if incumplimiento:
        resultado = [r for r in resultado if
                     (_re.match(r"^(\d+)\.", r["estado"]) and
                      _re.match(r"^(\d+)\.", r["estado"]).group(1) in _INCUMP_NUMS)]
    if estado_num:
        resultado = [r for r in resultado if
                     (_re.match(r"^(\d+)\.", r["estado"]) and
                      _re.match(r"^(\d+)\.", r["estado"]).group(1) == estado_num)]
    if q:
        resultado = [r for r in resultado if q in r["placa"].lower()
                     or q in r["contrato"].lower() or q in r["sede"].lower()]

    page  = max(1, int(request.args.get("page", 1)))
    limit = 50
    total = len(resultado)
    inicio = (page - 1) * limit
    pagina = resultado[inicio:inicio + limit]

    filas = [{
        "placa":    r["placa"],
        "tipo":     r["tipo"],
        "sede":     r["sede"],
        "contrato": r["contrato"],
        "fecha":    r["fecha_str"],
        "preop":    r["preop"],
        "estado":   r["estado"],
    } for r in pagina]

    estados_disponibles = sorted({r["estado"] for r in registros if r["estado"]})

    return jsonify({
        "filas":    filas,
        "total":    total,
        "page":     page,
        "pages":    (total + limit - 1) // limit,
        "estados":  estados_disponibles,
    })

