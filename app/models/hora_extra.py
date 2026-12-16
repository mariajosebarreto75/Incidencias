from datetime import datetime
from app.extensions import db

CONCEPTOS_HE = {
    "03": "HORA EXTRA DIURNA",
    "04": "HORA EXTRA NOCTURNA",
    "05": "HORA EXTRA DIURNA DOMINICAL O FESTIVA",
    "06": "HORA EXTRA NOCTURNA DOMINICAL O FESTIVA",
    "07": "RECARGO ORDINARIO DOMINICAL Y/O FESTIVO",
    "17": "RECARGO NOCTURNO ORDINARIO",
    "19": "RECARGO DOMINICAL NOCTURNO",
}

FACTOR_HE = {
    "03": 1.25,
    "04": 1.75,
    "05": 2.15,
    "06": 2.65,
    "07": 1.90,
    "17": 1.35,
    "19": 2.25,
}


# Jerarquía de aprobación (Administración General): coordinador reporta → director aprueba → NEO valida.
# Mientras el registro esté en uno de estos estados, NEO no lo ve ni lo puede validar.
ESTADO_PEND_DIRECTOR = "PENDIENTE DIRECTOR"
ESTADO_RECH_DIRECTOR = "RECHAZADO DIRECTOR"
ESTADOS_DIRECTOR     = (ESTADO_PEND_DIRECTOR, ESTADO_RECH_DIRECTOR)


class HoraExtra(db.Model):
    __tablename__ = "horas_extras"

    id                  = db.Column(db.Integer, primary_key=True)
    contrato_id         = db.Column(db.Integer, db.ForeignKey("contratos.id"), nullable=False, index=True)
    fecha_labor         = db.Column(db.Date, nullable=False, index=True)
    cedula              = db.Column(db.String(50), nullable=False, index=True)
    nombre              = db.Column(db.String(200))
    recurso             = db.Column(db.String(200))
    id_concepto         = db.Column(db.String(10), nullable=False)
    tipo_he             = db.Column(db.String(200))
    horas_reportadas    = db.Column(db.Numeric(6, 2), nullable=False, default=0)
    horas_compensadas   = db.Column(db.Numeric(6, 2), default=0)
    placa               = db.Column(db.String(50))
    hora_inicio         = db.Column(db.String(20))
    hora_fin            = db.Column(db.String(20))
    autorizacion_sup    = db.Column(db.String(200))
    justificacion       = db.Column(db.Text)
    observacion         = db.Column(db.Text)
    valor_hora          = db.Column(db.Numeric(14, 2))
    valor_extra_nomina  = db.Column(db.Numeric(14, 2))
    valor_extra         = db.Column(db.Numeric(14, 2))

    # Validación NEO
    autorizacion_neo    = db.Column(db.String(30))
    horas_autorizadas   = db.Column(db.Numeric(6, 2))
    obs_neo             = db.Column(db.Text)
    estado              = db.Column(db.String(30), default="PENDIENTE", index=True)
    retroalimentacion   = db.Column(db.Text)
    retroalimentacion_por = db.Column(db.String(150))
    evidencia_neo       = db.Column(db.String(500))
    evidencia_consiliacion = db.Column(db.String(500))

    corte_id            = db.Column(db.Integer, db.ForeignKey("he_cortes.id"), index=True)

    # Aprobación del director (solo contratos con jerarquía, ej. Administración General)
    aprobado_director_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    fecha_aprob_director = db.Column(db.DateTime)
    obs_director         = db.Column(db.Text)

    __table_args__ = (
        db.Index("ix_he_contrato_fecha",  "contrato_id", "fecha_labor"),
        db.Index("ix_he_corte_estado",    "corte_id",    "estado"),
    )

    # Metadatos
    reportado_por_id    = db.Column(db.Integer, db.ForeignKey("users.id"))
    fecha_reporte       = db.Column(db.DateTime, default=datetime.now)
    validado_por_id     = db.Column(db.Integer, db.ForeignKey("users.id"))
    fecha_validacion    = db.Column(db.DateTime)

    contrato        = db.relationship("Contrato", backref="horas_extras")
    reportado_por   = db.relationship("User", foreign_keys=[reportado_por_id])
    validado_por    = db.relationship("User", foreign_keys=[validado_por_id])
    aprobado_director = db.relationship("User", foreign_keys=[aprobado_director_id])

    def to_dict(self):
        return {
            "id":                 self.id,
            "contrato_id":        self.contrato_id,
            "contrato":           self.contrato.contrato if self.contrato else "",
            "fecha_labor":        self.fecha_labor.isoformat() if self.fecha_labor else "",
            "cedula":             self.cedula,
            "nombre":             self.nombre or "",
            "recurso":            self.recurso or "",
            "id_concepto":        self.id_concepto,
            "tipo_he":            self.tipo_he or "",
            "horas_reportadas":   float(self.horas_reportadas or 0),
            "horas_compensadas":  float(self.horas_compensadas or 0),
            "placa":              self.placa or "",
            "hora_inicio":        self.hora_inicio or "",
            "hora_fin":           self.hora_fin or "",
            "autorizacion_sup":   self.autorizacion_sup or "",
            "justificacion":      self.justificacion or "",
            "observacion":        self.observacion or "",
            "valor_hora":         float(self.valor_hora) if self.valor_hora else None,
            "valor_extra_nomina": float(self.valor_extra_nomina) if self.valor_extra_nomina else None,
            "valor_extra":        float(self.valor_extra) if self.valor_extra else None,
            "autorizacion_neo":   self.autorizacion_neo or "",
            "horas_autorizadas":  float(self.horas_autorizadas) if self.horas_autorizadas is not None else None,
            "obs_neo":            self.obs_neo or "",
            "estado":             self.estado or "PENDIENTE",
            "reportado_por":      self.reportado_por.nombre_completo if self.reportado_por else "",
            "fecha_reporte":      self.fecha_reporte.strftime("%Y-%m-%d %H:%M") if self.fecha_reporte else "",
            "validado_por":       self.validado_por.nombre_completo if self.validado_por else "",
            "fecha_validacion":   self.fecha_validacion.strftime("%Y-%m-%d %H:%M") if self.fecha_validacion else "",
            "retroalimentacion":  self.retroalimentacion or "",
            "retroalimentacion_por": self.retroalimentacion_por or "",
            "evidencia_neo":      self.evidencia_neo or "",
            "evidencia_consiliacion": self.evidencia_consiliacion or "",
            "corte_id":           self.corte_id,
            "aprobado_director":  self.aprobado_director.nombre_completo if self.aprobado_director else "",
            "fecha_aprob_director": self.fecha_aprob_director.strftime("%Y-%m-%d %H:%M") if self.fecha_aprob_director else "",
            "obs_director":       self.obs_director or "",
        }
