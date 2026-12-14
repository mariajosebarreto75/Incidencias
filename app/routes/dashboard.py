from datetime import date

from flask import (
    Blueprint,
    url_for,
    redirect,
    render_template,
    abort,
    request,
)

from flask_login import (
    login_required,
    current_user
)

from sqlalchemy import func, extract, case
from app.extensions import db
from app.models.reporte_operacional import ReporteOperacional
from app.models.hora_extra import HoraExtra
from app.models.compromiso import Compromiso
from app.models.contrato import Contrato
from app.models.user import User


dashboard = Blueprint(
    "dashboard",
    __name__
)


# ======================
# DIRECTOR
# ======================

@dashboard.route("/director")
@login_required
def director():
    u = current_user
    if u.rol.lower() not in ("director", "admin"):
        abort(403)
    es_admin = u.rol.lower() == "admin"
    groups = []

    rep_items = []
    # Director de Administración General: no maneja reportes operacionales, solo horas extras
    from app.routes.coordinador import _ids_solo_admin_general, _kpi_tiles_he
    ids_admin_gral = None if es_admin else _ids_solo_admin_general(u)
    if (es_admin or u.tiene_permiso("neo_reportes")) and ids_admin_gral is None:
        rep_items.append({"label": "Panel de Reportes NEO", "icon": "bi-clipboard-data-fill",
                           "url": url_for("coordinador.panel_reportes"),
                           "desc": "Valide y gestione reportes operacionales"})
        rep_items.append({"label": "Distribución Operativa", "icon": "bi-diagram-3-fill",
                           "url": url_for("coordinador.distribucion_operativa"),
                           "desc": "Recursos, cuadrillas y órdenes de trabajo"})
    if u.tiene_permiso("indicadores") or es_admin:
        rep_items.append({"label": "Indicadores", "icon": "bi-speedometer2",
                           "url": url_for("dashboard.indicadores"),
                           "desc": "Dashboard gerencial de KPIs en tiempo real"})
    if rep_items:
        groups.append({"name": "Reportar y Operación", "icon": "bi-broadcast-pin",
                        "tint": "#0891B2", "links": rep_items})

    # Directores siempre pueden ingresar HE — es parte de su rol
    from app.routes.horas_extras import contar_pend_director
    pend_director = contar_pend_director(u)
    he_items = [{"label": f"Aprobar horas extras ({pend_director})" if pend_director else "Aprobar horas extras",
                 "icon": "bi-person-check-fill", "url": url_for("he_bp.he_aprobacion_director"),
                 "desc": "Horas que reportaron tus coordinadores, antes de ir a NEO"},
                {"label": "Registro / Validación", "icon": "bi-pencil-square",
                 "url": "/horas-extras", "desc": "Ingreso y validación de horas extras"}]
    if es_admin or u.tiene_permiso("dashboard_he"):
        he_items.append({"label": "Dashboard HE", "icon": "bi-bar-chart-line-fill",
                          "url": url_for("he_bp.he_dashboard"),
                          "desc": "KPIs, tipos de HE, límite legal y valor de nómina"})
    groups.append({"name": "Horas Extras", "icon": "bi-clock-history",
                    "tint": "#8B5CF6", "links": he_items})

    seg_items = []
    if u.tiene_permiso("bi_seguimiento"):
        seg_items.append({"label": "Archivo de Seguimiento", "icon": "bi-folder2-open",
                           "url": url_for("coordinador.bi_seguimiento"),
                           "desc": "Informe operacional de seguimiento (Power BI)"})
    if u.tiene_permiso("bi_inspecciones"):
        seg_items.append({"label": "Inspecciones", "icon": "bi-search",
                           "url": "https://app.powerbi.com/view?r=eyJrIjoiYWYwYmRhZWQtOWYzNC00OWYxLWJkM2MtZGU5ZTk5MDU4ZTMxIiwidCI6ImU1NjkzYWJkLWViMTEtNDk5Mi05OGE5LThhNjRhODJkNTRhYiJ9",
                           "ext": True, "desc": "Indicador de inspecciones (Power BI)"})
    if u.tiene_permiso("preoperacionales") or u.tiene_permiso("preoperacionales_dashboard") or es_admin:
        seg_items.append({"label": "Preoperacionales", "icon": "bi-clipboard-check-fill",
                           "url": url_for("coordinador.preoperacionales"),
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
        groups.append({"name": "Seguimiento y Calidad", "icon": "bi-clipboard2-data",
                        "tint": "#16A34A", "links": seg_items})

    comp_items_d = []
    if es_admin or u.tiene_permiso("compromisos_reuniones"):
        comp_items_d.append({"label": "Reuniones", "icon": "bi-calendar3", "url": url_for("compromisos.reuniones"),
                              "desc": "Programación de reuniones por contrato"})
    if es_admin or u.tiene_permiso("compromisos_checklist"):
        comp_items_d.append({"label": "Checklist", "icon": "bi-list-check", "url": url_for("compromisos.checklist"),
                              "desc": "Checklist de reuniones realizadas"})
    if es_admin or u.tiene_permiso("compromisos_agenda"):
        comp_items_d.append({"label": "Agenda", "icon": "bi-journal-check", "url": url_for("compromisos.lista"),
                              "desc": "Compromisos pendientes y atrasados"})
    if comp_items_d:
        groups.append({"name": "Compromisos", "icon": "bi-calendar-check", "tint": "#D97706", "links": comp_items_d})

    if es_admin or u.tiene_permiso("gps"):
        groups.append({"name": "GPS", "icon": "bi-geo-alt-fill", "tint": "#DC2626",
                        "links": [{"label": "Rastrear", "icon": "bi-map",
                                   "url": "https://plataforma.sistemagps.online/ui/map/objects",
                                   "ext": True, "desc": "Mapa de vehículos en vivo"}]})

    if es_admin or u.tiene_permiso("excesos.ver"):
        from flask import url_for as _uf
        exc_links_d = [{"label": "Excesos registrados", "icon": "bi-speedometer",
                        "url": _uf("excesos.lista"), "desc": "Listado y seguimiento de excesos de velocidad"}]
        if es_admin or u.tiene_permiso("excesos.reportar"):
            exc_links_d.append({"label": "Reportar exceso", "icon": "bi-plus-circle-fill",
                                 "url": _uf("excesos.nuevo"), "desc": "Registrar nuevo evento de exceso"})
        groups.append({"name": "Control de Excesos de Velocidad", "icon": "bi-speedometer2", "tint": "#991b1b", "links": exc_links_d})

    from datetime import datetime as _dt
    hoy = date.today()
    hora_real = _dt.now().hour
    greeting = "Buenos días" if hora_real < 12 else ("Buenas tardes" if hora_real < 18 else "Buenas noches")
    today_str = hoy.strftime("%A, %d de %B de %Y").capitalize()
    mes_ini = hoy.replace(day=1)
    if ids_admin_gral is not None:
        kpi_tiles = [
            {"icon": "bi-person-check-fill", "bg": "#FEF3C7", "color": "#D97706",
             "label": "Por aprobar", "value": pend_director, "sub": "registros de tus coordinadores"},
        ] + _kpi_tiles_he(ids_admin_gral, mes_ini, hoy)
    else:
        he_mes_raw = db.session.query(func.sum(HoraExtra.horas_reportadas)).filter(
            HoraExtra.fecha_labor >= mes_ini, HoraExtra.fecha_labor <= hoy
        ).scalar()
        kpi_tiles = [
            {"icon": "bi-file-earmark-text-fill", "bg": "#E0F2FE", "color": "#0369a1",
             "label": "Reportes totales", "value": ReporteOperacional.query.count(), "sub": "en el sistema"},
            {"icon": "bi-clock-history", "bg": "#EDE9FE", "color": "#7C3AED",
             "label": "HE del mes", "value": round(he_mes_raw or 0, 1), "sub": "horas extras registradas"},
            {"icon": "bi-x-circle", "bg": "#FEF3C7", "color": "#D97706",
             "label": "No conformes", "value": ReporteOperacional.query.filter_by(conformidad_neo="No conforme").count(), "sub": "reportes no conformes"},
            {"icon": "bi-journal-check", "bg": "#DCFCE7", "color": "#16A34A",
             "label": "Compromisos", "value": Compromiso.query.filter(Compromiso.estado.in_(["Pendiente", "Reprogramado"])).count(), "sub": "pendientes / vencidos"},
        ]
    return render_template(
        "shared/home_universal.html",
        page_title="Director",
        home_url=url_for("dashboard.director"),
        role_sub="Panel Directivo",
        welcome_sub="Supervisión estratégica y operativa",
        greeting=greeting,
        today_str=today_str,
        groups=groups,
        kpi_tiles=kpi_tiles,
        alerta={
            "icon": "bi-bell-fill",
            "texto": f"Tienes {pend_director} registro(s) de horas extras pendientes por aprobar. "
                     "NEO no los revisa hasta que los apruebes.",
            "url": url_for("he_bp.he_aprobacion_director"),
            "boton": "Revisar y aprobar",
        } if pend_director else None,
    )


# ======================
# PORTAL DE GERENCIA
# ======================

@dashboard.route("/dashboard/indicadores")
@login_required
def indicadores():
    """Dashboard gerencial con KPIs en tiempo real."""
    rol = current_user.rol.lower()
    if rol not in ("admin", "gerente") and not current_user.tiene_permiso("indicadores"):
        abort(403)

    hoy = date.today()

    # ── Filtros activos (query params) ──────────────────────────
    f_contrato    = request.args.get("contrato", "").strip()
    f_tipo        = request.args.get("tipo", "").strip()
    f_conformidad = request.args.get("conformidad", "").strip()
    f_recurso     = request.args.get("recurso", "").strip()
    f_anio        = request.args.get("anio", "").strip()
    # Meses: uno o varios separados por coma ("10,11")
    f_meses       = sorted({int(m) for m in request.args.get("mes", "").split(",")
                            if m.strip().isdigit() and 1 <= int(m) <= 12})
    f_mes         = ",".join(str(m) for m in f_meses)
    # Días: uno o varios separados por coma ("3,7,15")
    f_dias        = sorted({int(d) for d in request.args.get("dia", "").split(",")
                            if d.strip().isdigit() and 1 <= int(d) <= 31})
    f_dia         = ",".join(str(d) for d in f_dias)
    # Semana del mes en bloques de 7 días: 1 = 1-7, 2 = 8-14, ... 5 = 29-fin de mes
    f_semana      = request.args.get("semana", "").strip()
    if f_semana not in ("1", "2", "3", "4", "5"):
        f_semana = ""

    def base_q():
        return ReporteOperacional.query.filter(*base_agg())

    def base_agg():
        # devuelve lista de condiciones para queries con db.session.query(...)
        conds = []
        if f_contrato:
            conds.append(ReporteOperacional.contrato == f_contrato)
        if f_tipo:
            conds.append(ReporteOperacional.tipo_incidencia == f_tipo)
        if f_conformidad:
            conds.append(ReporteOperacional.conformidad_neo == f_conformidad)
        if f_recurso:
            conds.append(ReporteOperacional.recurso == f_recurso)
        if f_anio:
            conds.append(extract("year", ReporteOperacional.fecha_reporte) == int(f_anio))
        if f_meses:
            conds.append(extract("month", ReporteOperacional.fecha_reporte).in_(f_meses))
        dia_col = extract("day", ReporteOperacional.fecha_reporte)
        if f_semana:
            ini = (int(f_semana) - 1) * 7 + 1
            conds.append(dia_col.between(ini, ini + 6))
        if f_dias:
            conds.append(dia_col.in_(f_dias))
        return conds

    # ── Reportes operacionales — una sola query con CASE/WHEN ──────
    extra = base_agg()
    _neo_row = db.session.query(
        func.count(ReporteOperacional.id).label("total"),
        func.sum(func.cast(ReporteOperacional.estado == "Abierto",    db.Integer)).label("abiertos"),
        func.sum(func.cast(ReporteOperacional.estado == "Respondido", db.Integer)).label("respondidos"),
        func.sum(func.cast(ReporteOperacional.estado == "Cerrado",    db.Integer)).label("cerrados"),
        func.sum(func.cast(ReporteOperacional.conformidad_neo == "Conforme",    db.Integer)).label("conformes"),
        func.sum(func.cast(ReporteOperacional.conformidad_neo == "No conforme", db.Integer)).label("no_conf"),
        func.sum(func.cast(ReporteOperacional.fecha_reporte == hoy,   db.Integer)).label("hoy"),
    ).filter(*extra).one()
    neo_total       = _neo_row.total       or 0
    neo_abiertos    = _neo_row.abiertos    or 0
    neo_respondidos = _neo_row.respondidos or 0
    neo_cerrados    = _neo_row.cerrados    or 0
    neo_conformes   = _neo_row.conformes   or 0
    neo_no_conf     = _neo_row.no_conf     or 0
    neo_hoy         = _neo_row.hoy         or 0

    # ── Totales de impacto (con filtros activos) ─────────────────
    _imp_row = db.session.query(
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.sum(ReporteOperacional.afectacion_economica).label("afectacion"),
        func.count(func.distinct(ReporteOperacional.fecha_reporte)).label("dias"),
    ).filter(*extra).one()
    impacto_total = {
        "horas":      round(float(_imp_row.horas      or 0), 1),
        "afectacion": int(_imp_row.afectacion or 0),
        "dias":       int(_imp_row.dias       or 0),
    }

    # ── Horas extras — una sola query ────────────────────────────
    _he_row = db.session.query(
        func.count(HoraExtra.id).label("total"),
        func.sum(func.cast(HoraExtra.estado == "PENDIENTE",  db.Integer)).label("pendiente"),
        func.sum(func.cast(HoraExtra.estado == "CONFORME",   db.Integer)).label("conforme"),
        func.sum(func.cast(HoraExtra.estado == "NO CONFORME",db.Integer)).label("no_conf"),
        func.sum(HoraExtra.horas_reportadas).label("hrs_rep"),
        func.sum(
            case((HoraExtra.estado.in_(["CONFORME", "DESCONTADA"]), HoraExtra.horas_autorizadas), else_=0)
        ).label("hrs_auth"),
    ).one()
    he_total     = _he_row.total     or 0
    he_pendiente = _he_row.pendiente or 0
    he_conforme  = _he_row.conforme  or 0
    he_no_conf   = _he_row.no_conf   or 0
    he_hrs_rep   = float(_he_row.hrs_rep  or 0)
    he_hrs_auth  = float(_he_row.hrs_auth or 0)

    # ── General ────────────────────────────────────────────────
    contratos_activos = Contrato.query.filter_by(activo=True).count()
    usuarios_activos  = User.query.filter_by(activo=True).count()

    # ── Lista de contratos para el filtro (sin aplicar filtro de contrato) ──
    todos_contratos_rows = db.session.query(
        ReporteOperacional.contrato
    ).group_by(ReporteOperacional.contrato)\
     .order_by(ReporteOperacional.contrato).all()
    todos_contratos = [r.contrato for r in todos_contratos_rows]

    # ── Lista de tipos para el filtro (sin aplicar filtro de tipo) ──
    todos_tipos_rows = db.session.query(
        ReporteOperacional.tipo_incidencia
    ).group_by(ReporteOperacional.tipo_incidencia)\
     .order_by(ReporteOperacional.tipo_incidencia).all()
    todos_tipos = [r.tipo_incidencia for r in todos_tipos_rows]

    # ── Lista de recursos para el filtro (top 60 por frecuencia, del contrato elegido) ──
    rec_q = db.session.query(
        ReporteOperacional.recurso,
        func.count(ReporteOperacional.id).label("n"),
    ).filter(ReporteOperacional.recurso.isnot(None), ReporteOperacional.recurso != "")
    if f_contrato:
        rec_q = rec_q.filter(ReporteOperacional.contrato == f_contrato)
    todos_recursos_rows = rec_q.group_by(ReporteOperacional.recurso)\
     .order_by(func.count(ReporteOperacional.id).desc())\
     .limit(60).all()
    todos_recursos = [r.recurso for r in todos_recursos_rows]
    if f_recurso and f_recurso not in todos_recursos:
        todos_recursos.append(f_recurso)

    # ── Fechas disponibles para cascada año→mes→día ───────────────
    fechas_rows = db.session.query(
        extract("year",  ReporteOperacional.fecha_reporte).label("y"),
        extract("month", ReporteOperacional.fecha_reporte).label("m"),
        extract("day",   ReporteOperacional.fecha_reporte).label("d"),
    ).group_by("y", "m", "d").order_by("y", "m", "d").all()

    # estructura: { "2025": { "1": [1,2,3,...], "2": [...] }, ... }
    from collections import defaultdict
    _fd: dict = defaultdict(lambda: defaultdict(list))
    for r in fechas_rows:
        _fd[str(int(r.y))][str(int(r.m))].append(int(r.d))
    fechas_disponibles = {y: dict(meses) for y, meses in _fd.items()}
    anios_disponibles = sorted(fechas_disponibles.keys(), reverse=True)

    # ── Por contrato (top 10 por horas afectadas) ─────────────────
    ctr_q = db.session.query(
        ReporteOperacional.contrato,
        func.count(ReporteOperacional.id).label("casos"),
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.sum(ReporteOperacional.afectacion_economica).label("afectacion"),
    )
    if extra:
        ctr_q = ctr_q.filter(*extra)
    contratos_rows = ctr_q.group_by(ReporteOperacional.contrato)\
        .order_by(func.sum(ReporteOperacional.horas_afectadas).desc())\
        .limit(10).all()

    contratos_data = [
        {
            "contrato": r.contrato,
            "casos": r.casos,
            "horas": round(float(r.horas or 0), 1),
            "afectacion": int(r.afectacion or 0),
        }
        for r in contratos_rows
    ]

    # ── Conformidad por contrato ──────────────────────────────────
    conf_q = db.session.query(
        ReporteOperacional.contrato,
        func.count(ReporteOperacional.id).label("total"),
        func.sum(func.cast(ReporteOperacional.estado == "Abierto",     db.Integer)).label("sin_respuesta"),
        func.sum(func.cast(ReporteOperacional.estado != "Abierto",     db.Integer)).label("con_respuesta"),
        func.sum(func.cast(ReporteOperacional.conformidad_neo == "Conforme",    db.Integer)).label("conformes"),
        func.sum(func.cast(ReporteOperacional.conformidad_neo == "No conforme", db.Integer)).label("no_conformes"),
    )
    if extra:
        conf_q = conf_q.filter(*extra)
    conf_rows = conf_q.group_by(ReporteOperacional.contrato)\
        .order_by(func.count(ReporteOperacional.id).desc()).all()

    contratos_conformidad = [
        {
            "contrato": r.contrato,
            "total": r.total or 0,
            "sin_respuesta": int(r.sin_respuesta or 0),
            "con_respuesta": int(r.con_respuesta or 0),
            "conformes": int(r.conformes or 0),
            "no_conformes": int(r.no_conformes or 0),
        }
        for r in conf_rows
    ]

    # ── Reportes por mes por contrato (para gráfico de líneas) ───────
    rmes_q = db.session.query(
        ReporteOperacional.contrato,
        extract("year",  ReporteOperacional.fecha_reporte).label("anio"),
        extract("month", ReporteOperacional.fecha_reporte).label("mes"),
        func.count(ReporteOperacional.id).label("total"),
        func.sum(func.cast(ReporteOperacional.estado == "Abierto", db.Integer)).label("sin_resp"),
    )
    if extra:
        rmes_q = rmes_q.filter(*extra)
    rmes_rows = rmes_q.group_by(
        ReporteOperacional.contrato,
        extract("year",  ReporteOperacional.fecha_reporte),
        extract("month", ReporteOperacional.fecha_reporte),
    ).order_by(
        extract("year",  ReporteOperacional.fecha_reporte),
        extract("month", ReporteOperacional.fecha_reporte),
    ).all()
    reportes_por_mes = [
        {
            "contrato": r.contrato or "—",
            "periodo":  f"{int(r.anio)}-{int(r.mes):02d}",
            "total":    int(r.total or 0),
            "sin_resp": int(r.sin_resp or 0),
        }
        for r in rmes_rows if r.anio and r.mes
    ]

    # ── Reportes por día por contrato ────────────────────────────
    rdia_q = db.session.query(
        ReporteOperacional.contrato,
        ReporteOperacional.fecha_reporte,
        func.count(ReporteOperacional.id).label("total"),
        func.sum(func.cast(ReporteOperacional.estado == "Abierto", db.Integer)).label("sin_resp"),
    )
    if extra:
        rdia_q = rdia_q.filter(*extra)
    rdia_rows = rdia_q.group_by(
        ReporteOperacional.contrato,
        ReporteOperacional.fecha_reporte,
    ).order_by(ReporteOperacional.fecha_reporte).all()
    reportes_por_dia = [
        {
            "contrato": r.contrato or "—",
            "periodo":  r.fecha_reporte.isoformat() if r.fecha_reporte else None,
            "total":    int(r.total or 0),
            "sin_resp": int(r.sin_resp or 0),
        }
        for r in rdia_rows if r.fecha_reporte
    ]

    # ── Por tipo de incidencia ────────────────────────────────────
    tip_q = db.session.query(
        ReporteOperacional.tipo_incidencia,
        func.count(ReporteOperacional.id).label("casos"),
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.sum(ReporteOperacional.afectacion_economica).label("afectacion"),
    )
    if extra:
        tip_q = tip_q.filter(*extra)
    tipos_rows = tip_q.group_by(ReporteOperacional.tipo_incidencia)\
        .order_by(func.count(ReporteOperacional.id).desc()).all()

    # Contratos distintos afectados por cada tipo
    contratos_por_tipo_q = db.session.query(
        ReporteOperacional.tipo_incidencia,
        func.count(func.distinct(ReporteOperacional.contrato)).label("n_contratos"),
    )
    if extra:
        contratos_por_tipo_q = contratos_por_tipo_q.filter(*extra)
    contratos_por_tipo = {
        r.tipo_incidencia: r.n_contratos
        for r in contratos_por_tipo_q.group_by(ReporteOperacional.tipo_incidencia).all()
    }

    tipos_data = [
        {
            "tipo": r.tipo_incidencia,
            "casos": r.casos,
            "horas": round(float(r.horas or 0), 1),
            "afectacion": int(r.afectacion or 0),
            "contratos": contratos_por_tipo.get(r.tipo_incidencia, 0),
        }
        for r in tipos_rows
    ]

    # ── Top 3 contratos por tipo (para filas expandibles) ─────────
    det_q = db.session.query(
        ReporteOperacional.tipo_incidencia,
        ReporteOperacional.contrato,
        func.count(ReporteOperacional.id).label("casos"),
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.avg(
            extract("hour", ReporteOperacional.hora_inicio) * 60 +
            extract("minute", ReporteOperacional.hora_inicio)
        ).label("avg_min_programada"),
        func.avg(
            extract("hour", ReporteOperacional.hora_fin) * 60 +
            extract("minute", ReporteOperacional.hora_fin)
        ).label("avg_min_real"),
    )
    if extra:
        det_q = det_q.filter(*extra)
    det_rows = det_q.filter(
        ReporteOperacional.contrato.isnot(None),
        ReporteOperacional.contrato != "",
    ).group_by(
        ReporteOperacional.tipo_incidencia,
        ReporteOperacional.contrato,
    ).all()

    from collections import defaultdict as _dd
    def _min_to_hhmm(val):
        if val is None:
            return None
        h, m = int(val // 60), int(val % 60)
        return f"{h:02d}:{m:02d}"

    _det: dict = _dd(list)
    for r in det_rows:
        prog = r.avg_min_programada
        real = r.avg_min_real
        retraso = None
        if prog is not None and real is not None:
            diff = real - prog
            if diff < 0:
                diff += 1440  # cruce de medianoche
            retraso_h = int(diff // 60)
            retraso_m = int(diff % 60)
            retraso = f"{retraso_h}:{retraso_m:02d}"
        _det[r.tipo_incidencia].append({
            "contrato": r.contrato,
            "casos": r.casos,
            "horas": round(float(r.horas or 0), 1),
            "avg_programada": _min_to_hhmm(prog),
            "avg_real": _min_to_hhmm(real),
            "retraso": retraso,
        })

    top_contratos_por_tipo = {
        tipo: sorted(rows, key=lambda x: x["casos"], reverse=True)[:3]
        for tipo, rows in _det.items()
    }

    # ── Por acción tomada ─────────────────────────────────────────
    acc_q = db.session.query(
        ReporteOperacional.accion_a_tomar,
        func.count(ReporteOperacional.id).label("casos"),
    ).filter(ReporteOperacional.accion_a_tomar.isnot(None),
             ReporteOperacional.accion_a_tomar != "")
    if extra:
        acc_q = acc_q.filter(*extra)
    acciones_rows = acc_q.group_by(ReporteOperacional.accion_a_tomar)\
        .order_by(func.count(ReporteOperacional.id).desc()).all()

    acciones_data = [
        {"accion": r.accion_a_tomar, "casos": r.casos}
        for r in acciones_rows
    ]

    # ── Acciones a tomar: casos por contrato × recurso × acción ──
    # El front arma las vistas (por contrato, por recurso o ambas anidadas)
    acc_det_q = db.session.query(
        ReporteOperacional.contrato,
        ReporteOperacional.recurso,
        ReporteOperacional.accion_a_tomar,
        func.count(ReporteOperacional.id).label("casos"),
    )
    if extra:
        acc_det_q = acc_det_q.filter(*extra)
    acciones_por = [
        {
            "c": r.contrato or "—",
            "r": r.recurso or "—",
            "a": r.accion_a_tomar or "Sin acción",
            "n": r.casos,
        }
        for r in acc_det_q.group_by(
            ReporteOperacional.contrato,
            ReporteOperacional.recurso,
            ReporteOperacional.accion_a_tomar,
        ).all()
    ]

    # ── Evolución mensual ─────────────────────────────────────────
    evo_q = db.session.query(
        extract("year", ReporteOperacional.fecha_reporte).label("anio"),
        extract("month", ReporteOperacional.fecha_reporte).label("mes"),
        func.count(ReporteOperacional.id).label("casos"),
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.sum(ReporteOperacional.afectacion_economica).label("afectacion"),
    )
    if extra:
        evo_q = evo_q.filter(*extra)
    evolucion_rows = evo_q.group_by("anio", "mes").order_by("anio", "mes").all()

    meses_es = ["", "Ene", "Feb", "Mar", "Abr", "May", "Jun",
                "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]
    evolucion_data = [
        {
            "label": f"{meses_es[int(r.mes)]} {int(r.anio)}",
            "casos": r.casos,
            "horas": round(float(r.horas or 0), 1),
            "afectacion": int(r.afectacion or 0),
        }
        for r in evolucion_rows
    ]

    # ── Tabla de reportes detallada (aplica filtros) ──────────────
    reportes_rows = base_q()\
        .order_by(ReporteOperacional.fecha_reporte.desc(), ReporteOperacional.id.desc())\
        .limit(200).all()

    casos_atencion = [
        {
            "idx": i,
            "id": r.id,
            "contrato": r.contrato,
            "fecha": r.fecha_reporte.strftime("%d/%m/%Y") if r.fecha_reporte else "",
            "recurso": r.recurso or "—",
            "placa": r.placa or "—",
            "tipo_cuadrilla": r.tipo_cuadrilla or "—",
            "tipo": r.tipo_incidencia,
            "parametro_neo": r.parametro_neo or "—",
            "hora_inicio": r.hora_inicio.strftime("%H:%M") if r.hora_inicio else "—",
            "hora_fin": r.hora_fin.strftime("%H:%M") if r.hora_fin else "—",
            "duracion": r.duracion or "—",
            "horas": round(r.horas_afectadas or 0, 1),
            "afectacion": int(r.afectacion_economica or 0),
            "observacion": r.observacion or "",
            "accion": r.accion_a_tomar or "—",
            "parametro_coordinador": r.parametro_coordinador or "—",
            "respuesta": r.respuesta or "",
            "respondido_por": r.respondido_por or "—",
            "fecha_respuesta": r.fecha_respuesta.strftime("%d/%m/%Y %H:%M") if r.fecha_respuesta else "—",
            "conformidad": r.conformidad_neo or "—",
            "obs_conf": r.observacion_conformidad or "",
            "reportado_por": r.reportado_por or "—",
            "estado": r.estado,
            "orden_trabajo": r.orden_trabajo or "—",
            # Evidencias del reporte (quien reporta)
            "evidencia_1": r.evidencia_1 or "",
            "evidencia_2": r.evidencia_2 or "",
            # Evidencias del coordinador (quien responde)
            "evidencia_coor_1": r.evidencia_coor_1 or "",
            "evidencia_coor_2": r.evidencia_coor_2 or "",
            # Evidencia de conformidad NEO
            "evidencia_conformidad": r.evidencia_conformidad or "",
        }
        for i, r in enumerate(reportes_rows)
    ]

    # Top 5 más críticos por afectación económica — query dedicada (sin límite de 200)
    crit_q = db.session.query(ReporteOperacional)
    if extra:
        crit_q = crit_q.filter(*extra)
    crit_rows = crit_q.filter(
        ReporteOperacional.afectacion_economica.isnot(None),
        ReporteOperacional.afectacion_economica > 0,
    ).order_by(ReporteOperacional.afectacion_economica.desc()).limit(10).all()

    # Buscar el índice en casos_atencion para abrir el drawer, o usar -1 si no está
    _id_to_idx = {c["id"]: c["idx"] for c in casos_atencion}
    casos_criticos = [
        {
            "idx": _id_to_idx.get(r.id, -1),
            "id": r.id,
            "contrato": r.contrato,
            "fecha": r.fecha_reporte.strftime("%d/%m/%Y") if r.fecha_reporte else "",
            "recurso": r.recurso or "—",
            "tipo": r.tipo_incidencia,
            "horas": round(r.horas_afectadas or 0, 1),
            "afectacion": int(r.afectacion_economica or 0),
            "accion": r.accion_a_tomar or "—",
            "estado": r.estado,
        }
        for r in crit_rows
    ]

    # ── Recursos más reincidentes (top 8) ─────────────────────────
    rein_q = db.session.query(
        ReporteOperacional.recurso,
        func.count(ReporteOperacional.id).label("casos"),
        func.sum(ReporteOperacional.horas_afectadas).label("horas"),
        func.sum(ReporteOperacional.afectacion_economica).label("afectacion"),
    )
    if extra:
        rein_q = rein_q.filter(*extra)
    rein_rows = rein_q.filter(
        ReporteOperacional.recurso.isnot(None),
        ReporteOperacional.recurso != "",
    ).group_by(ReporteOperacional.recurso)\
     .order_by(func.count(ReporteOperacional.id).desc())\
     .limit(8).all()

    reincidentes = [
        {
            "recurso":    r.recurso,
            "casos":      r.casos,
            "horas":      round(float(r.horas or 0), 1),
            "afectacion": int(r.afectacion or 0),
        }
        for r in rein_rows
    ]

    stats = {
        "neo": {
            "total": neo_total, "abiertos": neo_abiertos,
            "con_respuesta": neo_respondidos, "cerrados": neo_cerrados,
            "conformes": neo_conformes, "no_conformes": neo_no_conf,
            "hoy": neo_hoy,
            "pct_conf": round(neo_conformes / neo_total * 100, 1) if neo_total else 0,
            "pct_no_conf": round(neo_no_conf / neo_total * 100, 1) if neo_total else 0,
        },
        "he": {
            "total": he_total, "pendiente": he_pendiente,
            "conforme": he_conforme, "no_conforme": he_no_conf,
            "hrs_reportadas": round(he_hrs_rep, 1),
            "hrs_autorizadas": round(he_hrs_auth, 1),
        },
        "general": {
            "contratos": contratos_activos,
            "usuarios": usuarios_activos,
            "hoy": hoy.strftime("%d/%m/%Y"),
        },
    }

    filtros_activos = {
        "contrato": f_contrato,
        "tipo": f_tipo,
        "conformidad": f_conformidad,
        "recurso": f_recurso,
        "anio": f_anio,
        "mes": f_mes,
        "meses": f_meses,
        "dia": f_dia,
        "dias": f_dias,
        "semana": f_semana,
        "count": sum(1 for v in [f_contrato, f_tipo, f_conformidad, f_recurso, f_anio, f_mes, f_dia, f_semana] if v),
    }

    rol = current_user.rol.lower()
    if rol == "neo":
        _home_url = url_for("neo.home_neo")
    elif rol in ("coordinador",):
        _home_url = url_for("coordinador.dashboard_coordinador")
    elif rol == "supervisor":
        _home_url = url_for("coordinador.dashboard_supervisor")
    elif rol == "gerente":
        _home_url = url_for("dashboard.dashboards_hub")
    elif rol == "admin":
        _home_url = url_for("admin_bp.dashboard")
    else:
        _home_url = url_for("dashboard.dashboards_hub")

    return render_template(
        "dashboard/indicadores.html",
        stats=stats,
        todos_contratos=todos_contratos,
        todos_tipos=todos_tipos,
        todos_recursos=todos_recursos,
        contratos_data=contratos_data,
        contratos_conformidad=contratos_conformidad,
        reportes_por_mes=reportes_por_mes,
        reportes_por_dia=reportes_por_dia,
        tipos_data=tipos_data,
        acciones_data=acciones_data,
        acciones_por=acciones_por,
        evolucion_data=evolucion_data,
        casos_atencion=casos_atencion,
        casos_criticos=casos_criticos,
        reincidentes=reincidentes,
        impacto_total=impacto_total,
        top_contratos_por_tipo=top_contratos_por_tipo,
        filtros_activos=filtros_activos,
        fechas_disponibles=fechas_disponibles,
        anios_disponibles=anios_disponibles,
        home_url=_home_url,
    )


@dashboard.route("/dashboard/hub")
@login_required
def dashboards_hub():
    """Portal de inicio del rol gerente (vista ejecutiva de solo lectura)."""
    if current_user.rol.lower() not in ("gerente", "admin"):
        abort(403)
    groups = [
        {
            "name": "Dashboards Ejecutivos", "icon": "bi-bar-chart-line-fill", "tint": "#0891B2",
            "links": [
                {"label": "Indicadores Gerenciales", "icon": "bi-speedometer2", "url": url_for("dashboard.indicadores"),
                 "desc": "KPIs en tiempo real: reportes, horas extras y compromisos"},
                {"label": "Dashboard HE", "icon": "bi-clock-history", "url": url_for("he_bp.he_dashboard"),
                 "desc": "KPIs de horas extras, tipos de HE, límite legal y valor de nómina"},
                {"label": "Preoperacionales", "icon": "bi-truck", "url": url_for("coordinador.preoperacionales"),
                 "desc": "Estado de inspecciones preoperacionales por sede y contrato"},
            ],
        },
    ]
    g = current_user
    comp_items_g = []
    if g.rol.lower() == "admin" or g.tiene_permiso("compromisos_reuniones"):
        comp_items_g.append({"label": "Reuniones", "icon": "bi-calendar3", "url": url_for("compromisos.reuniones"),
                              "desc": "Programación de reuniones por contrato"})
    if g.rol.lower() == "admin" or g.tiene_permiso("compromisos_checklist"):
        comp_items_g.append({"label": "Checklist", "icon": "bi-list-check", "url": url_for("compromisos.checklist"),
                              "desc": "Checklist de reuniones realizadas"})
    if g.rol.lower() == "admin" or g.tiene_permiso("compromisos_agenda"):
        comp_items_g.append({"label": "Agenda", "icon": "bi-journal-check", "url": url_for("compromisos.lista"),
                              "desc": "Compromisos pendientes y atrasados"})
    if comp_items_g:
        groups.append({"name": "Compromisos", "icon": "bi-calendar-check", "tint": "#D97706", "links": comp_items_g})

    if g.rol.lower() == "admin" or g.tiene_permiso("excesos.ver"):
        exc_links_g = [{"label": "Excesos registrados", "icon": "bi-speedometer",
                        "url": url_for("excesos.lista"), "desc": "Listado y seguimiento de excesos de velocidad"}]
        if g.rol.lower() == "admin" or g.tiene_permiso("excesos.reportar"):
            exc_links_g.append({"label": "Reportar exceso", "icon": "bi-plus-circle-fill",
                                 "url": url_for("excesos.nuevo"), "desc": "Registrar nuevo evento de exceso"})
        groups.append({"name": "Control de Excesos de Velocidad", "icon": "bi-speedometer2", "tint": "#991b1b", "links": exc_links_g})

    from datetime import date as _date, datetime as _dt
    _Rep = ReporteOperacional
    _HE  = HoraExtra
    _Comp = Compromiso
    hoy = _date.today()
    mes_ini = hoy.replace(day=1)
    hora_real = _dt.now().hour
    greeting = "Buenos días" if hora_real < 12 else ("Buenas tardes" if hora_real < 18 else "Buenas noches")
    today_str = hoy.strftime("%A, %d de %B de %Y").capitalize()
    he_mes_raw = db.session.query(db.func.sum(_HE.horas_reportadas)).filter(_HE.fecha_labor >= mes_ini, _HE.fecha_labor <= hoy).scalar()
    kpi_tiles = [
        {"icon":"bi-file-earmark-bar-graph","bg":"#E0F2FE","color":"#0369a1","label":"Reportes totales","value":_Rep.query.count(),"sub":"en el sistema"},
        {"icon":"bi-clock-history","bg":"#EDE9FE","color":"#7C3AED","label":"HE del mes","value":round(he_mes_raw or 0,1),"sub":"horas extras registradas"},
        {"icon":"bi-x-circle","bg":"#FEF3C7","color":"#D97706","label":"No conformes","value":_Rep.query.filter(_Rep.conformidad_neo=="No conforme").count(),"sub":"reportes no conformes"},
        {"icon":"bi-journal-check","bg":"#DCFCE7","color":"#16A34A","label":"Compromisos","value":_Comp.query.filter(_Comp.estado.in_(["Pendiente","Reprogramado"])).count(),"sub":"pendientes / vencidos"},
    ]
    return render_template(
        "shared/home_universal.html",
        page_title="Gerencia",
        home_url=url_for("dashboard.dashboards_hub"),
        role_sub="Portal Ejecutivo",
        welcome_sub="Portal ejecutivo de gerencia",
        greeting=greeting,
        today_str=today_str,
        groups=groups,
        kpi_tiles=kpi_tiles,
        home_endpoint=None,
    )
