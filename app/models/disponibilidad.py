import json
from datetime import datetime

from app.extensions import db


class DispSede(db.Model):
    """Recursos contratados por sede (base para calcular los esperados del día)."""
    __tablename__ = "disp_sedes"

    id                   = db.Column(db.Integer, primary_key=True)
    sede                 = db.Column(db.String(50), nullable=False, unique=True)
    recursos_contratados = db.Column(db.Integer, nullable=False, default=0)
    actualizado_en       = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)
    actualizado_por      = db.Column(db.String(100))

    def __repr__(self):
        return f"<DispSede {self.sede}={self.recursos_contratados}>"


class DispDia(db.Model):
    """Resultado de la disponibilidad de una sede en un día (una fila por fecha + sede)."""
    __tablename__ = "disp_dias"
    __table_args__ = (db.UniqueConstraint("fecha", "sede", name="uq_disp_dia_fecha_sede"),)

    id                   = db.Column(db.Integer, primary_key=True)
    fecha                = db.Column(db.Date, nullable=False, index=True)
    sede                 = db.Column(db.String(50), nullable=False)
    tipo_dia             = db.Column(db.String(20), nullable=False)       # completo | medio
    motivo_dia           = db.Column(db.String(100))                      # Domingo, Festivo: ..., Manual
    factor               = db.Column(db.Numeric(4, 2), nullable=False)    # 1.00 | 0.50
    recursos_contratados = db.Column(db.Integer, nullable=False)
    recursos_esperados   = db.Column(db.Numeric(8, 2), nullable=False)    # contratados × factor
    recursos_plan_neo    = db.Column(db.Integer, nullable=False, default=0)
    recursos_trabajaron  = db.Column(db.Integer, nullable=False, default=0)
    disponibilidad       = db.Column(db.Numeric(6, 2), nullable=False)    # % (tope 100)
    total_alertas        = db.Column(db.Integer, nullable=False, default=0)
    detalle_json         = db.Column(db.Text, nullable=False, default="[]")
    alertas_json         = db.Column(db.Text, nullable=False, default="[]")
    resumen_json         = db.Column(db.Text, nullable=False, default="{}")
    archivo_sede         = db.Column(db.String(255))
    archivo_neo          = db.Column(db.String(255))
    carga_id             = db.Column(db.Integer)                          # DispCarga de origen
    cargado_por          = db.Column(db.String(100))
    creado_en            = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    @property
    def detalle(self):
        return json.loads(self.detalle_json or "[]")

    @property
    def alertas(self):
        return json.loads(self.alertas_json or "[]")

    @property
    def resumen(self):
        return json.loads(self.resumen_json or "{}")

    def __repr__(self):
        return f"<DispDia {self.fecha} {self.sede} {self.disponibilidad}%>"


class DispCarga(db.Model):
    """
    Archivos de un día ya leídos (filas originales) y las correcciones hechas en la
    pantalla de validación. Permite recalcular en vivo y volver a corregir un día guardado.
    """
    __tablename__ = "disp_cargas"

    id                = db.Column(db.Integer, primary_key=True)
    fecha             = db.Column(db.Date, nullable=False, index=True)
    estado            = db.Column(db.String(20), nullable=False, default="borrador")  # borrador | confirmada
    tipo_dia          = db.Column(db.String(20), nullable=False, default="auto")      # auto | completo | medio
    datos_json        = db.Column(db.Text, nullable=False)
    correcciones_json = db.Column(db.Text, nullable=False, default="{}")
    archivos_json     = db.Column(db.Text, nullable=False, default="{}")
    creado_por        = db.Column(db.String(100))
    creado_en         = db.Column(db.DateTime, default=datetime.now)
    actualizado_en    = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    @property
    def datos(self):
        return json.loads(self.datos_json)

    @property
    def correcciones(self):
        return json.loads(self.correcciones_json or "{}")

    @property
    def archivos(self):
        return json.loads(self.archivos_json or "{}")


class DispAlias(db.Model):
    """Corrección de código recordada: cada vez que aparezca `origen` se usa `codigo`."""
    __tablename__ = "disp_alias"

    id         = db.Column(db.Integer, primary_key=True)
    origen     = db.Column(db.String(120), nullable=False, unique=True)  # valor original normalizado
    ejemplo    = db.Column(db.String(255))                               # cómo venía en el Excel
    codigo     = db.Column(db.String(50), nullable=False)
    creado_por = db.Column(db.String(100))
    creado_en  = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)
