from flask import Flask, redirect, url_for
from sqlalchemy import text

from config import Config

from app.extensions import db, migrate, login_manager, scheduler
from app.models.user import User
from app.models.distribucion_operativa import DistribucionOperativa
from app.models.contrato import Contrato
from app.models.persona import Persona
from app.models.meta_operativa import MetaOperativa
from app.models.parametro_neo import ParametroNeo
from app.models.tipo_desvio import TipoDesvio
from app.models.reporte_operacional import ReporteOperacional
from app.models.user_contrato import UserContrato
from app.models.recurso_contrato import RecursoContrato
from app.models.placa_contrato import PlacaContrato
from app.models.actividad import Actividad
from app.models.accion_tomar import AccionTomar
from app.models.parametro_coor import ParametroCoor
from app.models.notificacion import Notificacion
from app.models.hora_extra import HoraExtra
from app.models.supervisor import Supervisor
from app.models.he_corte import HeCorte
from app.models.he_config import HeConfig
from app.models.semaforo import SemaforoCalificacion
from app.models.compromiso import Compromiso, HistorialReprogramacion
from app.models.reunion import Reunion
from app.models.personal_hesego import PersonalHesego  # noqa: F401 — registra tabla
from app.models.escalamiento import EscalamientoIncidencia
from app.models.parq_cliente import ParqCliente        # noqa: F401
from app.models.parq_tarifa  import ParqTarifa         # noqa: F401
from app.models.parq_pago    import ParqPago           # noqa: F401
from app.models.parq_salida  import ParqSalida         # noqa: F401
from app.models.parq_cierre  import ParqCierre         # noqa: F401
from app.models.parq_servicio import (ParqServicio, ParqServicioMaterial,  # noqa: F401
                                      ParqFactura, ParqFacturaItem, ParqFacturaConfig,
                                      ParqInsumo, ParqInsumoMov)
from app.models.disponibilidad import DispSede, DispDia, DispCarga, DispAlias  # noqa: F401
from app.models.exceso_velocidad import ExcesoVelocidad  # noqa: F401
from app.routes.auth import auth
from app.routes.dashboard import dashboard
from app.routes.coordinador import coordinador
from app.routes.neo import neo
from app.routes.admin import admin_bp
from app.routes.notificaciones import notif_bp
from app.routes.horas_extras import he_bp
from app.routes.compromisos import compromisos_bp
from app.routes.escalamiento import esc_bp
from app.routes.parqueadero  import parq_bp
from app.routes.parq_servicios import parq_serv_bp
from app.routes.parq_inventario import parq_inv_bp
from app.routes.disponibilidad import disp_bp
from app.routes.excesos import excesos_bp


# Lock de Postgres para que, con gunicorn -w N, solo un worker arranque el
# scheduler (si no, cada worker corre su propia copia y los jobs se disparan
# N veces por ciclo). La conexión se mantiene abierta a propósito: el lock
# se libera automáticamente cuando el worker muere y esa conexión se cierra.
_SCHEDULER_LOCK_ID = 727100501
_scheduler_lock_conn = None

_MIGRACIONES = [
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS acceso_dashboard BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS permisos TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS telefono_whatsapp VARCHAR(20)",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS supervisor VARCHAR(200)",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS valor_hora NUMERIC(14,2)",
    "ALTER TABLE horas_extras ALTER COLUMN estado TYPE VARCHAR(30)",
    "ALTER TABLE horas_extras ALTER COLUMN autorizacion_neo TYPE VARCHAR(30)",
    # Migrar supervisores a relación M2M (eliminar columna vieja si existe)
    "ALTER TABLE supervisores DROP COLUMN IF EXISTS contrato_id",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS placa VARCHAR(20)",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS hora_inicio VARCHAR(10)",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS hora_fin VARCHAR(10)",
    "ALTER TABLE reportes_operacionales ADD COLUMN IF NOT EXISTS revisado_reunion BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE reportes_operacionales ADD COLUMN IF NOT EXISTS revisado_reunion_por VARCHAR(150)",
    "ALTER TABLE reportes_operacionales ADD COLUMN IF NOT EXISTS fecha_revision_reunion TIMESTAMP",
    "ALTER TABLE reportes_operacionales ADD COLUMN IF NOT EXISTS numero_recursos INTEGER",
    "ALTER TABLE reportes_operacionales ADD COLUMN IF NOT EXISTS meta_promedio NUMERIC(10,2)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS contrasena VARCHAR(255)",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_changed_at TIMESTAMP",
    # Admin nunca necesita cambio obligatorio
    "UPDATE users SET must_change_password = FALSE WHERE rol = 'admin'",
    "ALTER TABLE reuniones ADD COLUMN IF NOT EXISTS recurrente BOOLEAN NOT NULL DEFAULT FALSE",
    # Aprobación del director (jerarquía Administración General)
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS aprobado_director_id INTEGER REFERENCES users(id)",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS fecha_aprob_director TIMESTAMP",
    "ALTER TABLE horas_extras ADD COLUMN IF NOT EXISTS obs_director TEXT",
    # Disponibilidad: vínculo del día con la carga validada
    "ALTER TABLE disp_dias ADD COLUMN IF NOT EXISTS carga_id INTEGER",
    # Parqueadero: materiales de mecánica que salen del inventario de insumos
    "ALTER TABLE parq_servicio_materiales ADD COLUMN IF NOT EXISTS insumo_id INTEGER REFERENCES parq_insumos(id)",
    "ALTER TABLE parq_servicio_materiales ADD COLUMN IF NOT EXISTS costo_unitario NUMERIC(12,2)",
    # Parqueadero: modelo de factura editable y edición de facturas
    "ALTER TABLE parq_factura_config ADD COLUMN IF NOT EXISTS plantilla_json TEXT",
    "ALTER TABLE parq_facturas ADD COLUMN IF NOT EXISTS opciones_json TEXT",
    "ALTER TABLE parq_facturas ADD COLUMN IF NOT EXISTS editado_por VARCHAR(100)",
    "ALTER TABLE parq_facturas ADD COLUMN IF NOT EXISTS editado_en TIMESTAMP",
    # Parqueadero: factura agrupada (mecánica con mano de obra, trabajo realizado y materiales)
    "ALTER TABLE parq_factura_items ADD COLUMN IF NOT EXISTS seccion VARCHAR(20)",
    "ALTER TABLE parq_factura_items ADD COLUMN IF NOT EXISTS servicio_id INTEGER",
    "ALTER TABLE parq_factura_items ADD COLUMN IF NOT EXISTS placa VARCHAR(20)",
    "ALTER TABLE parq_factura_items ADD COLUMN IF NOT EXISTS kilometraje INTEGER",
    "ALTER TABLE parq_factura_items ADD COLUMN IF NOT EXISTS detalle TEXT",
]

# Cambios de datos que se aplican UNA sola vez (quedan registrados en migraciones_datos).
_DATOS_UNA_VEZ = [
    ("2026-12-01_lavadas_descripcion",
     "UPDATE parq_servicios SET descripcion = 'PRESTACIÓN SERVICIO LAVADO DE VEHÍCULO' "
     "WHERE tipo = 'lavada' AND eliminado = false"),
]

_SUPERVISORES_SEED = [
    "ALVAREZ BUSTAMANTE PEDRO ANTONIO", "ARANAGA QUINTERO JULIAN ANDRES",
    "BOLANOS PAZ PEDRO LUIS", "ARAUJO CALERO JAIME ANDRES",
    "MARULANDA ROMERO BRAHIAM DANIEL", "OSPINA CORTES NICOLAS",
    "TORRES RUBIO YERLEY", "CANIZALES RAMIREZ JULIAN ANDRES",
    "CARMONA SANCHEZ JONNIER ALBERTO", "CASTILLO MEDINA LUISA FERNANDA",
    "LOSADA REINOSO DANIEL ALEJANDRO", "RODRIGUEZ GODOY ANDREA",
    "SALAZAR MENDOZA SAMANTA", "DELGADO RODRIGUEZ ANDRES CAMILO",
    "DONOSO PAVA CAMILO ANDRES", "ECHEVERRY LEAL EDER",
    "ASCENCIO LEYTON DIEGO ALEJANDRO", "FABIAN ROGELES ARIAS",
    "FRANCO AVALO MICHAEL CRISTHIAN", "GALEANO FRANCO ALEJANDRO",
    "BARENO FERRO BRAYAN JOAQUIN", "GUSTAVO ADOLFO FORERO GONZALEZ",
    "GUZMAN WHILINTONG", "HERNANDEZ ORTIZ FRANCISCO JAVIER",
    "HERNANDEZ TUTA HAMILTON RICARDO", "LEAL DUCUARA SANIL",
    "LLANOS LASSO DIEGO RAUL", "LOPEZ MORALES CRISTHIAN ANDRES",
    "CASTRO SOTELO YUDY PAOLA", "MARIN ESTRADA FERNAN",
    "CONDE CARRENO CRISTIAN CAMILO", "MAZUERA CORREA CAMILO",
    "MENDEZ CARTAGENA JESSIKA PAOLA", "MENDEZ HERNANDEZ VICTOR AUGUSTO",
    "MOLINA CASTRO JULIAN ANDRES", "MORALES BURITICA PEDRO ALEJANDRO",
    "NORENA MANZANO STHEFANY", "CONDE CERQUERA DIEGO FERNANDO",
    "ORTIZ ORTEGA EUDIS JESUS", "ORTIZ RIVAS NEDERLAN",
    "OSPINA REINOSA OSCAR DANILO", "ESCOBAR BARCO BRIGGIT",
    "OVALLE SANTOS JHON EDINSON FERNANDO", "PALMA GOMEZ YEISSON ANDRES",
    "GOMEZ HERRERA CLAUDIA JAZMIN", "RETAMOZO MAGREGO DANNA VANESSA",
    "NUNEZ NUSTES LUIS MIGUEL", "RODRIGUEZ GALVIS HUGO ARMANDO",
    "RINCON ALAPE JOSE ALIRIO", "ROLON REDONDO JORGE HUMBERTO",
    "ROMERO LIZARRALDE DIEGO ARMANDO", "ROPERO CANIZARES DIEGO ARMANDO",
    "SAENZ PRIETO CARLOS ARMANDO", "AMORTEGUI AGUIRRE WILLIAM STID",
    "SALDANA OREJUELA CARMEN INES", "SANCHEZ MOYA ERIKA PATRICIA",
    "SANTANDER ORTIZ JUAN SEBASTIAN", "TORRES ARENAS CRISTOBAL",
    "TORRES ARIAS ALEXANDER", "PEDROZA ANAZCO LAURA LIZETH",
    "TOVAR MIRA LEONARDO", "VANEGAS AREVALO RODRIGO ALBEIRO",
    "VIDAL CASTANEDA KAREN JULIETH", "VILLEGAS OLMOS CRISTHIAN DAVID",
    "ZAPATA ARANGO JOSE BERTULIO", "ALVARADO LEANDRO",
    "PICON AGUILAR JOHANA MARCELA", "PEREZ VASQUEZ JARED DAVID",
    "CASTRO LUIS FERNANDO",
]


_REUNIONES_RECURRENTES_SEED = [
    # (titulo, dia_semana 0=lun…5=sab, hora_inicio, hora_fin)
    ("Reunión Seguimiento - Norte de Santander (CW356942) - Pérdidas - Cúcuta", 0, "08:30", "09:30"),
    ("Valle Norte Integral (2876) - LYR - Zarzal - Tuluá",                      1, "08:00", "08:30"),
    ("Valle Norte Integral (2876) - OYMM - Zarzal",                             1, "08:30", "09:30"),
    ("Valle Norte Integral (2876) - OYMM - Buga - Tuluá",                       1, "15:00", "15:30"),
    ("Valle Norte Integral (2876) - LYR - Buga",                                1, "15:30", "16:30"),
    ("Reunión Seguimiento Valle Sur (1983) - OYMM - Jamundí - Palmira",         2, "08:30", "10:00"),
    ("Reunión Seguimiento Valle Sur (1983) - LYR - Jamundí",                    2, "10:00", "11:00"),
    ("Reunión Seguimiento Tolima (021) - OYMM - Chaparral - Espinal",           3, "08:30", "09:30"),
    ("Reunión Seguimiento Tolima (021) - LYR - Chaparral - Espinal",            3, "09:30", "10:30"),
    ("Reunión Seguimiento - CW368183 - Bucaramanga",                            3, "14:00", "15:00"),
    ("Reunión de Seguimiento - CW369121 - Barrancabeja",                        3, "15:00", "15:30"),
    ("Reunión Seguimiento Nodo de Eficiencia Operacional",                      3, "15:30", "17:00"),
    ("Tolima Mantenimiento (2258) - MTTO - Chaparral",                          4, "08:00", "09:00"),
    ("Tolima Mantenimiento (2258) - MTTO - Espinal",                            4, "09:00", "10:00"),
    ("VALIDACIÓN CONTRATO FOTOVOLTAICO",                                        4, "14:30", "15:30"),
]

# Fecha de referencia: semana del 2026-09-28 (lunes)
_REF_WEEK_START = __import__('datetime').date(2026, 9, 28)


def _seed_reuniones_recurrentes():
    from datetime import date as _date
    try:
        if Reunion.query.filter_by(recurrente=True).count() == 0:
            ref = _date(2026, 9, 28)  # lunes
            for titulo, dia, hi, hf in _REUNIONES_RECURRENTES_SEED:
                from datetime import timedelta
                fecha = ref + timedelta(days=dia)
                db.session.add(Reunion(
                    titulo=titulo,
                    fecha=fecha,
                    hora_inicio=hi,
                    hora_fin=hf,
                    recurrente=True,
                    creado_por="sistema",
                ))
            db.session.commit()
            print(f"[Seed] {len(_REUNIONES_RECURRENTES_SEED)} reuniones recurrentes insertadas")
    except Exception as e:
        db.session.rollback()
        print(f"[Seed reuniones] Error: {e}")


def _seed_supervisores():
    try:
        if Supervisor.query.count() == 0:
            for nombre in _SUPERVISORES_SEED:
                db.session.add(Supervisor(nombre=nombre))
            db.session.commit()
            print(f"[Seed] {len(_SUPERVISORES_SEED)} supervisores insertados")
    except Exception as e:
        db.session.rollback()
        print(f"[Seed supervisores] Error: {e}")


def _auto_migrar():
    # Cada sentencia en su propia transacción: si una falla, las demás se aplican igual
    for sql in _MIGRACIONES:
        try:
            db.session.execute(text(sql))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"[Migración] Error en «{sql[:80]}»: {e}")

    try:
        db.session.execute(text("CREATE TABLE IF NOT EXISTS migraciones_datos ("
                                 "nombre VARCHAR(100) PRIMARY KEY, aplicada_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"[Datos] No se pudo crear migraciones_datos: {e}")
        return
    for nombre, sql in _DATOS_UNA_VEZ:
        try:
            if db.session.execute(text("SELECT 1 FROM migraciones_datos WHERE nombre = :n"),
                                  {"n": nombre}).first():
                continue
            r = db.session.execute(text(sql))
            db.session.execute(text("INSERT INTO migraciones_datos (nombre) VALUES (:n)"), {"n": nombre})
            db.session.commit()
            print(f"[Datos] {nombre}: {r.rowcount} fila(s)")
        except Exception as e:
            db.session.rollback()
            print(f"[Datos] Error en {nombre}: {e}")


_PWD_DEFAULT = "Hesego2026*"

def _hashear_passwords_planos():
    """
    Al arrancar:
    - Texto plano → hashea y guarda en contrasena.
    - Hash sin contrasena visible → resetea a _PWD_DEFAULT para que el admin pueda verla
      y el usuario pueda ingresar con la contraseña por defecto.
    """
    try:
        usuarios = User.query.all()
        cambiados = 0
        for u in usuarios:
            if not u.password_hash:
                continue
            es_hash = u.password_hash.startswith(("pbkdf2:", "scrypt:"))
            if not es_hash:
                # Texto plano: hashear conservando el valor visible
                u.set_password(u.password_hash)
                cambiados += 1
            elif not u.contrasena:
                # Hash existente sin contraseña visible: resetear a default conocido
                u.set_password(_PWD_DEFAULT)
                cambiados += 1
        if cambiados:
            db.session.commit()
            print(f"[Auth] {cambiados} contraseña(s) normalizadas al arrancar.")
    except Exception as e:
        db.session.rollback()
        print(f"[Auth] Error al normalizar passwords: {e}")


def _tiene_lock_scheduler(app):
    global _scheduler_lock_conn
    try:
        with app.app_context():
            conn = db.engine.connect()
            adquirido = conn.execute(
                text("SELECT pg_try_advisory_lock(:id)"), {"id": _SCHEDULER_LOCK_ID}
            ).scalar()
    except Exception as e:
        # Si la BD no está disponible al arrancar, este worker simplemente
        # no corre el scheduler en vez de tumbar el arranque de toda la app.
        print(f"[Scheduler] No se pudo adquirir el lock ({e}); scheduler deshabilitado en este worker")
        return False
    if adquirido:
        _scheduler_lock_conn = conn
        return True
    conn.close()
    return False


def create_app():
    app = Flask(
        __name__,
        template_folder='app/templates',
        static_folder='app/static'
    )

    app.config.from_object(Config)

    # Cargar overrides de configuración guardados desde el admin
    import json as _json, os as _os
    _cfg_override = _os.path.join(_os.path.dirname(__file__), "data", "preop_config.json")
    if _os.path.exists(_cfg_override):
        try:
            with open(_cfg_override, encoding="utf-8") as _f:
                _ov = _json.load(_f)
            if _ov.get("PREOP_SHAREPOINT_URL") is not None:
                app.config["PREOP_SHAREPOINT_URL"] = _ov["PREOP_SHAREPOINT_URL"]
            if _ov.get("PREOP_REFRESH_MINUTES") is not None:
                app.config["PREOP_REFRESH_MINUTES"] = int(_ov["PREOP_REFRESH_MINUTES"])
        except Exception as _e:
            print(f"[Config] No se pudo leer preop_config.json: {_e}")

    # Extensiones
    db.init_app(app)
    migrate.init_app(app, db)
    login_manager.init_app(app)

    # Crea tablas nuevas y aplica migraciones de columnas (seguro con IF NOT EXISTS)
    with app.app_context():
        db.create_all()
        _auto_migrar()
        _seed_supervisores()
        _seed_reuniones_recurrentes()
        _hashear_passwords_planos()

    # Scheduler
    import os
    app.config["SCHEDULER_API_ENABLED"] = False
    if not scheduler.running and _tiene_lock_scheduler(app):
        scheduler.init_app(app)

        # Sincroniza el plan del día automáticamente cada 10 minutos
        @scheduler.task("interval", id="sync_plan_gps", minutes=10, misfire_grace_time=60)
        def job_sync_plan():
            with app.app_context():
                from app.services.sincronizar_plan import sincronizar_plan
                sincronizar_plan()  # sin args → hoy

        # Verifica timeouts de escalamientos cada 2 minutos
        @scheduler.task("interval", id="verificar_escalamientos", minutes=2, misfire_grace_time=30)
        def job_escalamientos():
            with app.app_context():
                from app.services.escalamiento_service import verificar_timeouts
                verificar_timeouts()

        # Preoperacionales — sincronización periódica desde SharePoint
        _preop_minutes = app.config.get("PREOP_REFRESH_MINUTES", 30)

        @scheduler.task("interval", id="sync_preoperacionales",
                        minutes=_preop_minutes, misfire_grace_time=120)
        def job_sync_preoperacionales():
            with app.app_context():
                from app.services.preoperacionales_service import sincronizar
                sincronizar()

        # Sincronización inicial al arrancar (no esperar el primer intervalo)
        import threading as _threading
        def _sync_inicial():
            import time as _time
            _time.sleep(5)  # esperar que la app termine de arrancar
            with app.app_context():
                from app.services.preoperacionales_service import sincronizar
                sincronizar()
        _threading.Thread(target=_sync_inicial, daemon=True).start()

        # Evita doble arranque con el reloader de Flask en modo debug
        if not app.debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
            scheduler.start()
            # Sincronización inicial al arrancar para que los datos estén disponibles de inmediato
            try:
                with app.app_context():
                    from app.services.sincronizar_plan import sincronizar_plan
                    resultado = sincronizar_plan()
                    print(f"[Plan GPS] Sync inicial: {resultado}")
            except Exception as e:
                print(f"[Plan GPS] Sync inicial falló: {e}")

            try:
                with app.app_context():
                    from app.services.preoperacionales_service import sincronizar
                    res = sincronizar()
                    print(f"[Preop] Sync inicial: {res}")
            except Exception as e:
                print(f"[Preop] Sync inicial falló: {e}")

    # Blueprints
    app.register_blueprint(auth)
    app.register_blueprint(dashboard)
    app.register_blueprint(coordinador)
    app.register_blueprint(neo)
    app.register_blueprint(admin_bp)
    app.register_blueprint(notif_bp)
    app.register_blueprint(he_bp)
    app.register_blueprint(compromisos_bp)
    app.register_blueprint(esc_bp)
    app.register_blueprint(parq_bp)
    app.register_blueprint(parq_serv_bp)
    app.register_blueprint(parq_inv_bp)
    app.register_blueprint(disp_bp)
    app.register_blueprint(excesos_bp)

    # Seed tarifas por defecto (solo si la tabla está vacía)
    with app.app_context():
        from app.routes.parqueadero import seed_tarifas
        seed_tarifas()

    # Login manager
    login_manager.login_view = "auth.login"

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    @app.route("/")
    def home():
        return redirect(url_for("auth.login"))

    # Bloquea acceso a rutas internas mientras haya un cambio de contraseña obligatorio pendiente
    @app.before_request
    def verificar_cambio_obligatorio():
        from flask import session, request as req, redirect, url_for
        if not session.get("mcp_uid"):
            return
        # Rutas permitidas mientras el usuario está en el flujo de cambio obligatorio
        rutas_permitidas = {
            "auth.cambio_obligatorio",
            "auth.cambio_obligatorio_guardar",
            "auth.logout",
            "auth.login",
            "static",
        }
        if req.endpoint and req.endpoint not in rutas_permitidas:
            return redirect(url_for("auth.cambio_obligatorio"))

    @app.template_global("static_v")
    def static_v(filename):
        """URL de un archivo estático con un parámetro de versión basado en su
        fecha de modificación, para que el navegador (y cualquier proxy/caché
        intermedio) descarguen la versión nueva cuando el archivo cambia, en
        vez de servir una copia vieja de un CSS/JS ya cacheada."""
        ruta = os.path.join(app.static_folder, filename)
        try:
            v = int(os.path.getmtime(ruta))
        except OSError:
            v = 0
        return f"{url_for('static', filename=filename)}?v={v}"

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=True)
