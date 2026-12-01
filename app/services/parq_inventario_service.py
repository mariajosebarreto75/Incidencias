"""
Inventario de insumos del parqueadero (mecánica / lavadas).

Reglas:
- El stock de un insumo es la suma de sus movimientos (compras +, consumos −, ajustes ±).
- El costo unitario es el promedio ponderado de las compras, recalculado en orden de fecha.
- Un material de mecánica ligado a un insumo descontable genera un movimiento "consumo"
  y guarda el costo del momento, para saber cuánto dejó.
- Los insumos de consumo libre (descontable=False, ej. grasa de cadena) no generan consumo:
  se pueden cobrar en el servicio, pero su compra se toma como gasto del periodo.
"""
from app.extensions import db
from app.models.parq_servicio import ParqInsumo, ParqInsumoMov


def _f(v):
    return float(v or 0)


def recalcular_insumo(ins: ParqInsumo):
    """Rehace stock, costo promedio y saldo de cada movimiento recorriendo el kardex en orden."""
    db.session.flush()
    movs = ParqInsumoMov.query.filter_by(insumo_id=ins.id)\
        .order_by(ParqInsumoMov.fecha, ParqInsumoMov.id).all()
    stock, costo = 0.0, None
    for m in movs:
        q = _f(m.cantidad)
        if m.tipo == "compra" and q > 0:
            u = _f(m.costo_unitario)
            costo = u if (stock <= 0 or costo is None) else (stock * costo + q * u) / (stock + q)
        stock = round(stock + q, 4)
        m.stock_despues = round(stock, 2)
    ins.stock = round(stock, 2)
    if costo is not None:
        ins.costo_promedio = round(costo, 2)


def revertir_consumos(servicio_id):
    """Devuelve al inventario lo que un servicio había consumido (al editarlo o eliminarlo)."""
    afectados = set()
    for mov in ParqInsumoMov.query.filter_by(servicio_id=servicio_id, tipo="consumo").all():
        afectados.add(mov.insumo)
        db.session.delete(mov)
    for ins in afectados:
        recalcular_insumo(ins)
    return afectados


def registrar_consumos(servicio, usuario):
    """Crea los movimientos de consumo de los materiales del servicio. Devuelve avisos de stock."""
    db.session.flush()            # asegura servicio.id
    afectados, avisos = set(), []
    for m in servicio.materiales:
        ins = m.insumo
        if not ins or not ins.descontable:
            continue
        cant = _f(m.cantidad)
        db.session.add(ParqInsumoMov(
            insumo_id=ins.id, fecha=servicio.fecha, tipo="consumo", cantidad=-cant,
            costo_unitario=_f(m.costo_unitario), valor_total=round(cant * _f(m.costo_unitario), 2),
            servicio_id=servicio.id, usuario=usuario,
            observaciones=f"{servicio.tipo_label} {servicio.placa}"[:300],
        ))
        afectados.add(ins)
    for ins in afectados:
        recalcular_insumo(ins)
        if _f(ins.stock) < 0:
            avisos.append(f"{ins.nombre} quedó con stock negativo ({_f(ins.stock):g} {ins.unidad}). "
                          "Registra la compra para cuadrar el inventario.")
        elif ins.bajo_minimo:
            avisos.append(f"{ins.nombre}: quedan {_f(ins.stock):g} {ins.unidad} (mínimo {_f(ins.stock_minimo):g}).")
    return avisos
