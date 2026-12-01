"""
Servicios del parqueadero (lavadas y mecánica) y su facturación.

Reparto de la mano de obra: si `aplica_reparto` está marcado, la mano de obra se divide
entre el dueño (`pct_propio`, por defecto 60%) y el socio (el resto, 40%).
Los materiales de mecánica nunca entran al reparto: son 100% del dueño.
"""
import json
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

    @property
    def costo_materiales(self):
        """Costo conocido de los materiales (los de inventario descontable)."""
        return round(sum(m.costo_total for m in self.materiales if m.costo_total is not None), 2)

    @property
    def venta_materiales_con_costo(self):
        return round(sum(m.total for m in self.materiales if m.costo_total is not None), 2)

    @property
    def ganancia_propia(self):
        """Mi parte de la mano de obra + lo que dejan los materiales (venta − costo conocido).
        Los materiales sin costo registrado cuentan completos (no se sabe cuánto costaron)."""
        return round(self.ingreso_propio - self.costo_materiales, 2)

    def __repr__(self):
        return f"<ParqServicio {self.tipo} {self.placa} {self.fecha}>"


class ParqServicioMaterial(db.Model):
    __tablename__ = "parq_servicio_materiales"

    id             = db.Column(db.Integer, primary_key=True)
    servicio_id    = db.Column(db.Integer, db.ForeignKey("parq_servicios.id"), nullable=False, index=True)
    descripcion    = db.Column(db.String(200), nullable=False)
    cantidad       = db.Column(db.Numeric(10, 2), nullable=False, default=1)
    valor_unitario = db.Column(db.Numeric(12, 2), nullable=False, default=0)

    # Si salió del inventario: insumo usado y su costo al momento de usarlo (para la ganancia)
    insumo_id      = db.Column(db.Integer, db.ForeignKey("parq_insumos.id"), nullable=True, index=True)
    costo_unitario = db.Column(db.Numeric(12, 2), nullable=True)

    servicio = db.relationship("ParqServicio", back_populates="materiales")
    insumo   = db.relationship("ParqInsumo")

    @property
    def total(self):
        return round(_f(self.cantidad) * _f(self.valor_unitario), 2)

    @property
    def costo_total(self):
        """Costo de lo usado; None si no se conoce (material manual o insumo de consumo libre)."""
        if self.costo_unitario is None:
            return None
        return round(_f(self.cantidad) * _f(self.costo_unitario), 2)


class ParqInsumo(db.Model):
    """
    Insumo / repuesto del inventario.

    - descontable=True: cada vez que se usa en una mecánica se descuenta del stock y su costo
      (promedio ponderado de las compras) se resta de la venta para saber cuánto deja.
    - descontable=False (consumo libre, ej. grasa y lubricante de cadena): no se sabe cuánto
      se gasta por moto, así que no se descuenta; su compra se toma como gasto del periodo.
    """
    __tablename__ = "parq_insumos"

    id             = db.Column(db.Integer, primary_key=True)
    nombre         = db.Column(db.String(150), nullable=False, unique=True)
    area           = db.Column(db.String(15), nullable=False, default="mecanica")  # mecanica | lavada | general
    categoria      = db.Column(db.String(60))
    unidad         = db.Column(db.String(20), nullable=False, default="und")
    descontable    = db.Column(db.Boolean, nullable=False, default=True)
    stock          = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    stock_minimo   = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    costo_promedio = db.Column(db.Numeric(12, 2), nullable=False, default=0)   # por unidad
    precio_venta   = db.Column(db.Numeric(12, 2), nullable=False, default=0)   # por unidad
    activo         = db.Column(db.Boolean, nullable=False, default=True)
    notas          = db.Column(db.Text)
    creado_por     = db.Column(db.String(100))
    creado_en      = db.Column(db.DateTime, default=datetime.now, nullable=False)
    actualizado_en = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)

    movimientos = db.relationship("ParqInsumoMov", back_populates="insumo",
                                  order_by="ParqInsumoMov.id.desc()", lazy="dynamic")

    @property
    def ganancia_unitaria(self):
        return _f(self.precio_venta) - _f(self.costo_promedio)

    @property
    def margen(self):
        """% de la venta que queda como ganancia. No aplica a consumo libre: se compra por
        tarro y se cobra por uso, así que costo y precio no son de la misma unidad."""
        pv = _f(self.precio_venta)
        return round(self.ganancia_unitaria / pv * 100, 1) if pv and self.descontable else None

    @property
    def markup(self):
        """% de ganancia sobre lo que costó."""
        c = _f(self.costo_promedio)
        return round(self.ganancia_unitaria / c * 100, 1) if c and self.descontable else None

    @property
    def valor_stock(self):
        """Lo que vale lo que hay. Incluye los de consumo libre: su stock sube con cada compra
        y baja solo cuando se ajusta a mano (ej. se acabó el tarro)."""
        return round(max(_f(self.stock), 0) * _f(self.costo_promedio), 2)

    @property
    def bajo_minimo(self):
        return _f(self.stock_minimo) > 0 and _f(self.stock) <= _f(self.stock_minimo) \
            or (self.descontable and _f(self.stock) < 0)

    @property
    def area_label(self):
        return {"mecanica": "Mecánica", "lavada": "Lavadas", "general": "General"}.get(self.area, self.area)


class ParqInsumoMov(db.Model):
    """Kardex: compras (+), consumos en servicios (−) y ajustes por conteo físico (±)."""
    __tablename__ = "parq_insumo_movs"

    id             = db.Column(db.Integer, primary_key=True)
    insumo_id      = db.Column(db.Integer, db.ForeignKey("parq_insumos.id"), nullable=False, index=True)
    fecha          = db.Column(db.Date, nullable=False, index=True)
    tipo           = db.Column(db.String(15), nullable=False)          # compra | consumo | ajuste
    cantidad       = db.Column(db.Numeric(12, 2), nullable=False)      # con signo
    costo_unitario = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    valor_total    = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    stock_despues  = db.Column(db.Numeric(12, 2))
    proveedor      = db.Column(db.String(150))
    servicio_id    = db.Column(db.Integer, db.ForeignKey("parq_servicios.id"), nullable=True, index=True)
    observaciones  = db.Column(db.String(300))
    usuario        = db.Column(db.String(100))
    creado_en      = db.Column(db.DateTime, default=datetime.now, nullable=False)

    insumo   = db.relationship("ParqInsumo", back_populates="movimientos")
    servicio = db.relationship("ParqServicio")

    @property
    def tipo_label(self):
        return {"compra": "Compra", "consumo": "Uso en servicio", "ajuste": "Ajuste"}.get(self.tipo, self.tipo)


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
    # Qué se muestra en esta factura y datos adicionales (null = usa el modelo de la configuración)
    opciones_json     = db.Column(db.Text)
    editado_por       = db.Column(db.String(100))
    editado_en        = db.Column(db.DateTime)

    items     = db.relationship("ParqFacturaItem", back_populates="factura",
                                cascade="all, delete-orphan", order_by="ParqFacturaItem.orden")
    servicios = db.relationship("ParqServicio", back_populates="factura")

    @property
    def agrupada(self):
        return any(it.seccion for it in self.items)

    def bloques(self):
        """Arma la factura por secciones: una por cada mecánica, luego lavadas y otros cobros."""
        mecanicas, lavadas, otros = {}, [], []
        for it in self.items:
            if it.seccion in ("mano_obra", "material"):
                b = mecanicas.setdefault(it.servicio_id or f"x{it.id}", {
                    "tipo": "mecanica", "fecha": it.fecha, "placa": it.placa, "kilometraje": it.kilometraje,
                    "detalle": None, "mano_obra": [], "materiales": [], "subtotal": 0.0})
                if it.seccion == "mano_obra":
                    b["mano_obra"].append(it)
                    b["detalle"] = b["detalle"] or it.detalle
                    b["fecha"] = it.fecha or b["fecha"]
                else:
                    b["materiales"].append(it)
                for k in ("placa", "kilometraje"):
                    b[k] = b[k] or getattr(it, k)
                b["subtotal"] += _f(it.total)
            elif it.seccion == "lavada":
                lavadas.append(it)
            else:
                otros.append(it)
        out = sorted(mecanicas.values(), key=lambda b: (b["fecha"] is None, b["fecha"] or datetime.min.date()))
        if lavadas:
            out.append({"tipo": "lavadas", "items": lavadas, "subtotal": sum(_f(i.total) for i in lavadas)})
        if otros:
            out.append({"tipo": "otros", "items": otros, "subtotal": sum(_f(i.total) for i in otros)})
        return out

    def opciones(self, cfg=None):
        base = cfg.plantilla() if cfg else None
        return leer_opciones_factura(self.opciones_json, base) if self.opciones_json else \
            (base or leer_opciones_factura(None))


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
    # Agrupación en la factura: mano_obra | material | lavada | otro (null = factura antigua, lista plana)
    seccion        = db.Column(db.String(20))
    servicio_id    = db.Column(db.Integer)          # servicio de origen (agrupa mano de obra + materiales)
    placa          = db.Column(db.String(20))
    kilometraje    = db.Column(db.Integer)
    detalle        = db.Column(db.Text)             # "Trabajo realizado" de la mecánica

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
    plantilla_json        = db.Column(db.Text)     # modelo de factura: qué campos se muestran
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

    def plantilla(self):
        return leer_opciones_factura(self.plantilla_json)


# Partes de la factura que se pueden mostrar u ocultar: clave → (etiqueta, valor por defecto)
FACTURA_OPCIONES = {
    "forma_pago":  ("Forma de pago (contado / crédito)", False),
    "placa":       ("Placa", False),
    "fecha_items": ("Fecha en cada renglón", True),
    "nota_legal":  ("Nota legal", True),
    "pie":         ("Pie de página", True),
    "elaborado":   ("Firma «Elaborado por»", False),
    "recibido":    ("Firma «Recibido (firma y cédula)»", False),
}


def leer_opciones_factura(raw, base=None):
    """Opciones de la factura con valores por defecto. `datos` = renglones extra [{label, valor}]."""
    try:
        d = json.loads(raw) if raw else {}
        if not isinstance(d, dict):
            d = {}
    except (ValueError, TypeError):
        d = {}
    base = base or {}
    out = {k: bool(d.get(k, base.get(k, dflt))) for k, (_, dflt) in FACTURA_OPCIONES.items()}
    datos = d.get("datos", base.get("datos", []))
    out["datos"] = [{"label": str(x.get("label") or "")[:60], "valor": str(x.get("valor") or "")[:300]}
                    for x in (datos if isinstance(datos, list) else [])
                    if isinstance(x, dict) and (x.get("label") or x.get("valor"))]
    return out
