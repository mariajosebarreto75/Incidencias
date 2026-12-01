"""
Servicios del parqueadero (lavadas y mecánica) y su facturación.

Reparto de la mano de obra: si `aplica_reparto` está marcado, la mano de obra se divide
entre el dueño (`pct_propio`, por defecto 60%) y el socio (el resto, 40%).
Los materiales de mecánica nunca entran al reparto: son 100% del dueño.
"""
from datetime import datetime
from app.extensions import db


def _f(v):
    return float(v or 0)


class ParqServicio(db.Model):
    __tablename__ = "parq_servicios"

    id               = db.Column(db.Integer, primary_key=True)
    tipo             = db.Column(db.String(15), nullable=False, index=True)   # lavada | mecanica
    fecha            = db.Column(db.Date, nullable=False, index=True)
    placa            = db.Column(db.String(20), nullable=False, index=True)
    cliente_id       = db.Column(db.Integer, db.ForeignKey("parq_clientes.id"), nullable=True)
    cliente_nombre   = db.Column(db.String(200))
    cliente_telefono = db.Column(db.String(30))
    descripcion      = db.Column(db.String(300))
    kilometraje      = db.Column(db.Integer)                                  # solo mecánica
    valor_mano_obra  = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    valor_materiales = db.Column(db.Numeric(12, 2), nullable=False, default=0)  # suma de materiales
    aplica_reparto   = db.Column(db.Boolean, nullable=False, default=False)
    pct_propio       = db.Column(db.Numeric(5, 2), nullable=False, default=60)
    pagado           = db.Column(db.Boolean, nullable=False, default=False, index=True)
    fecha_pago       = db.Column(db.Date)
    medio_pago       = db.Column(db.String(20))                               # efectivo | transferencia
    entidad_pago     = db.Column(db.String(50))
    factura_id       = db.Column(db.Integer, db.ForeignKey("parq_facturas.id"), nullable=True, index=True)
    observaciones    = db.Column(db.Text)
    registrado_por   = db.Column(db.String(100))
    creado_en        = db.Column(db.DateTime, default=datetime.now, nullable=False)
    actualizado_en   = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)
    eliminado        = db.Column(db.Boolean, nullable=False, default=False)
    eliminado_por    = db.Column(db.String(100))
    eliminado_en     = db.Column(db.DateTime)

    cliente    = db.relationship("ParqCliente")
    factura    = db.relationship("ParqFactura", back_populates="servicios")
    materiales = db.relationship("ParqServicioMaterial", back_populates="servicio",
                                 cascade="all, delete-orphan", order_by="ParqServicioMaterial.id")

    # ── cálculos ──
    @property
    def total(self):
        """Lo que se le cobra al cliente: mano de obra + materiales."""
        return _f(self.valor_mano_obra) + _f(self.valor_materiales)

    @property
    def parte_socio(self):
        if not self.aplica_reparto:
            return 0.0
        return round(_f(self.valor_mano_obra) * (100 - _f(self.pct_propio)) / 100, 2)

    @property
    def parte_propia_mano_obra(self):
        return _f(self.valor_mano_obra) - self.parte_socio

    @property
    def ingreso_propio(self):
        """Lo que queda para el dueño: su parte de la mano de obra + todos los materiales."""
        return self.parte_propia_mano_obra + _f(self.valor_materiales)

    @property
    def tipo_label(self):
        return "Lavada" if self.tipo == "lavada" else "Mecánica"

    def __repr__(self):
        return f"<ParqServicio {self.tipo} {self.placa} {self.fecha}>"


class ParqServicioMaterial(db.Model):
    __tablename__ = "parq_servicio_materiales"

    id             = db.Column(db.Integer, primary_key=True)
    servicio_id    = db.Column(db.Integer, db.ForeignKey("parq_servicios.id"), nullable=False, index=True)
    descripcion    = db.Column(db.String(200), nullable=False)
    cantidad       = db.Column(db.Numeric(10, 2), nullable=False, default=1)
    valor_unitario = db.Column(db.Numeric(12, 2), nullable=False, default=0)

    servicio = db.relationship("ParqServicio", back_populates="materiales")

    @property
    def total(self):
        return round(_f(self.cantidad) * _f(self.valor_unitario), 2)


class ParqFactura(db.Model):
    __tablename__ = "parq_facturas"

    id                = db.Column(db.Integer, primary_key=True)
    numero            = db.Column(db.String(40), nullable=False, unique=True)
    consecutivo       = db.Column(db.Integer, nullable=False)
    fecha             = db.Column(db.Date, nullable=False, index=True)
    cliente_nombre    = db.Column(db.String(200), nullable=False)
    cliente_documento = db.Column(db.String(40))
    cliente_telefono  = db.Column(db.String(30))
    cliente_direccion = db.Column(db.String(200))
    placa             = db.Column(db.String(20))
    total             = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    forma_pago        = db.Column(db.String(30))          # contado | credito
    observaciones     = db.Column(db.Text)
    estado            = db.Column(db.String(15), nullable=False, default="emitida")  # emitida | anulada
    creado_por        = db.Column(db.String(100))
    creado_en         = db.Column(db.DateTime, default=datetime.now, nullable=False)
    anulada_por       = db.Column(db.String(100))
    anulada_en        = db.Column(db.DateTime)
    motivo_anulacion  = db.Column(db.String(300))
    # Copia de los datos del negocio al momento de emitirla (no cambia si luego se edita la configuración)
    emisor_json       = db.Column(db.Text, nullable=False, default="{}")

    items     = db.relationship("ParqFacturaItem", back_populates="factura",
                                cascade="all, delete-orphan", order_by="ParqFacturaItem.orden")
    servicios = db.relationship("ParqServicio", back_populates="factura")


class ParqFacturaItem(db.Model):
    __tablename__ = "parq_factura_items"

    id             = db.Column(db.Integer, primary_key=True)
    factura_id     = db.Column(db.Integer, db.ForeignKey("parq_facturas.id"), nullable=False, index=True)
    orden          = db.Column(db.Integer, nullable=False, default=0)
    fecha          = db.Column(db.Date)
    descripcion    = db.Column(db.String(300), nullable=False)
    cantidad       = db.Column(db.Numeric(10, 2), nullable=False, default=1)
    valor_unitario = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    total          = db.Column(db.Numeric(12, 2), nullable=False, default=0)

    factura = db.relationship("ParqFactura", back_populates="items")


class ParqFacturaConfig(db.Model):
    """Datos del negocio que salen en la factura y parámetros del reparto (una sola fila)."""
    __tablename__ = "parq_factura_config"

    id                    = db.Column(db.Integer, primary_key=True)
    nombre_negocio        = db.Column(db.String(200), nullable=False, default="Parqueadero")
    nit                   = db.Column(db.String(40))
    direccion             = db.Column(db.String(200))
    ciudad                = db.Column(db.String(100))
    telefono              = db.Column(db.String(60))
    correo                = db.Column(db.String(120))
    titulo_documento      = db.Column(db.String(60), nullable=False, default="Factura de venta")
    prefijo               = db.Column(db.String(10), nullable=False, default="FV")
    siguiente_consecutivo = db.Column(db.Integer, nullable=False, default=1)
    nota_legal            = db.Column(db.Text)
    pie_pagina            = db.Column(db.Text)
    pct_propio            = db.Column(db.Numeric(5, 2), nullable=False, default=60)
    nombre_socio          = db.Column(db.String(100), nullable=False, default="Socio")
    actualizado_por       = db.Column(db.String(100))
    actualizado_en        = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    @staticmethod
    def obtener():
        cfg = db.session.get(ParqFacturaConfig, 1)
        if not cfg:
            cfg = ParqFacturaConfig(id=1)
            db.session.add(cfg)
            db.session.commit()
        return cfg

    def emisor(self):
        return {k: getattr(self, k) or "" for k in (
            "nombre_negocio", "nit", "direccion", "ciudad", "telefono", "correo",
            "titulo_documento", "nota_legal", "pie_pagina")}
