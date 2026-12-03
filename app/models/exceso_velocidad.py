from datetime import datetime
from app.extensions import db


class ExcesoVelocidad(db.Model):
    __tablename__ = "excesos_velocidad"

    id               = db.Column(db.Integer, primary_key=True)
    sede             = db.Column(db.String(100), nullable=False, index=True)
    contrato         = db.Column(db.String(150), nullable=False, index=True)
    proceso          = db.Column(db.String(100))
    vehiculo         = db.Column(db.String(20), nullable=False)       # placa
    fecha            = db.Column(db.Date, nullable=False, index=True)
    hora_inicio      = db.Column(db.DateTime)
    hora_fin         = db.Column(db.DateTime)
    duracion         = db.Column(db.String(30))
    velocidad_max    = db.Column(db.Integer)
    posicion         = db.Column(db.String(100))
    nombre_conductor = db.Column(db.String(200))
    tipo_vehiculo    = db.Column(db.String(20))                        # Carro | Moto
    accion_sugerida  = db.Column(db.Text)
    envio_evidencia  = db.Column(db.String(200))
    obs              = db.Column(db.Text)

    # Campos que llena el coordinador
    accion_tomada    = db.Column(db.Text)
    atendido_por     = db.Column(db.String(100))
    atendido_en      = db.Column(db.DateTime)

    # Auditoría
    creado_por       = db.Column(db.String(100))
    creado_en        = db.Column(db.DateTime, default=datetime.now)
    eliminado        = db.Column(db.Boolean, default=False, nullable=False)
