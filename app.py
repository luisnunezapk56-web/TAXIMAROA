from decimal import Decimal
from functools import wraps
from flask import Flask, flash, redirect, render_template, request, session, url_for
import mysql.connector
from config import Config

app = Flask(__name__)
app.config.from_object(Config)


def get_conn():
    return mysql.connector.connect(**app.config["MYSQL_CONFIG"])


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "id_usuario" not in session:
            flash("Debes iniciar sesión primero.", "warning")
            return redirect(url_for("login"))
        return fn(*args, **kwargs)

    return wrapper


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        usuario = request.form.get("usuario", "").strip()
        contrasena = request.form.get("contrasena", "").strip()

        conn = None
        cur = None
        try:
            conn = get_conn()
            cur = conn.cursor(dictionary=True)
            cur.execute(
                """
                SELECT u.id_usuario, u.usuario, u.contraseña, u.estado, r.nombre_rol
                FROM usuarios u
                LEFT JOIN roles r ON u.id_rol = r.id_rol
                WHERE u.usuario = %s AND u.estado = 'ACTIVO'
                """,
                (usuario,),
            )
            row = cur.fetchone()
            if row and row["contraseña"] == contrasena:
                session["id_usuario"] = row["id_usuario"]
                session["usuario"] = row["usuario"]
                session["rol"] = row["nombre_rol"] or "Operador"
                flash(f"Sesión iniciada como {row['usuario']}.", "success")
                return redirect(url_for("dashboard"))
            flash("Credenciales inválidas o usuario inactivo.", "danger")
        except Error as e:
            flash(f"Error de conexión a MySQL: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("Sesión cerrada.", "info")
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    conn = None
    cur = None
    resumen = []
    materiales = []
    compras = []
    ventas = []
    stats = {
        "total_compras": Decimal("0.00"),
        "total_ventas": Decimal("0.00"),
        "total_producido": 0,
        "clientes": 0,
    }

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT * FROM vw_resumen_empresa ORDER BY id_modelo")
        resumen = cur.fetchall()

        cur.execute(
            """
            SELECT id_material, nombre_material, unidad_medida, stock, stock_minimo, costo_unitario
            FROM materiales
            ORDER BY id_material
            """
        )
        materiales = cur.fetchall()

        cur.execute(
            """
            SELECT c.id_compra, c.fecha_compra, c.total, p.nombre_empresa AS proveedor
            FROM compras c
            LEFT JOIN proveedores p ON c.id_proveedor = p.id_proveedor
            ORDER BY c.fecha_compra DESC, c.id_compra DESC
            LIMIT 6
            """
        )
        compras = cur.fetchall()

        cur.execute(
            """
            SELECT v.id_venta, v.fecha_venta, v.total, cl.nombre AS cliente, cl.empresa
            FROM ventas v
            LEFT JOIN clientes cl ON v.id_cliente = cl.id_cliente
            ORDER BY v.fecha_venta DESC, v.id_venta DESC
            LIMIT 6
            """
        )
        ventas = cur.fetchall()

        cur.execute("SELECT COALESCE(SUM(total), 0) AS s FROM compras")
        stats["total_compras"] = cur.fetchone()["s"]

        cur.execute("SELECT COALESCE(SUM(total), 0) AS s FROM ventas")
        stats["total_ventas"] = cur.fetchone()["s"]

        cur.execute("SELECT COALESCE(SUM(cantidad_producida), 0) AS s FROM produccion")
        stats["total_producido"] = cur.fetchone()["s"]

        cur.execute("SELECT COUNT(*) AS c FROM clientes")
        stats["clientes"] = cur.fetchone()["c"]

    except Error as e:
        flash(f"Error al cargar panel: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "dashboard.html",
        resumen=resumen,
        materiales=materiales,
        compras=compras,
        ventas=ventas,
        stats=stats,
    )


@app.route("/compras", methods=["GET", "POST"])
@login_required
def compras():
    conn = None
    cur = None

    if request.method == "POST":
        id_proveedor = request.form.get("id_proveedor", type=int)
        mat_ids = request.form.getlist("id_material[]")
        cants = request.form.getlist("cantidad[]")
        precios = request.form.getlist("precio_unitario[]")

        lineas = []
        total = Decimal("0.00")

        try:
            if not id_proveedor:
                raise ValueError("Selecciona un proveedor.")

            for m_id, cant, precio in zip(mat_ids, cants, precios):
                if not m_id or not cant or not precio:
                    continue
                m_int = int(m_id)
                c_dec = Decimal(str(cant))
                p_dec = Decimal(str(precio))
                if c_dec <= 0 or p_dec < 0:
                    raise ValueError("Cantidad debe ser mayor a 0 y precio no negativo.")
                sub = (c_dec * p_dec).quantize(Decimal("0.01"))
                total += sub
                lineas.append((m_int, c_dec, p_dec, sub))

            if not lineas:
                raise ValueError("Agrega al menos un material en la compra.")

            conn = get_conn()
            cur = conn.cursor()

            cur.execute(
                "INSERT INTO compras (id_proveedor, total) VALUES (%s, %s)",
                (id_proveedor, total),
            )
            id_compra = cur.lastrowid

            # Los triggers tr_aumentar_materiales y tr_compra_material actualizan materiales.stock
            for m_int, c_dec, p_dec, sub in lineas:
                cur.execute(
                    """
                    INSERT INTO detalle_compras (id_compra, id_material, cantidad, precio_unitario, subtotal)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (id_compra, m_int, c_dec, p_dec, sub),
                )

            conn.commit()
            flash(f"Compra #{id_compra} registrada por ${total:,.2f}.", "success")
            return redirect(url_for("compra_detalle", id_compra=id_compra))
        except (ValueError, Error) as e:
            if conn:
                conn.rollback()
            flash(f"Error al guardar compra: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    proveedores = []
    materiales = []
    lista_compras = []
    total_acumulado = Decimal("0.00")

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT id_proveedor, nombre_empresa, contacto FROM proveedores ORDER BY nombre_empresa")
        proveedores = cur.fetchall()

        cur.execute("SELECT id_material, nombre_material, unidad_medida, stock, costo_unitario FROM materiales ORDER BY id_material")
        materiales = cur.fetchall()

        cur.execute(
            """
            SELECT c.id_compra, c.fecha_compra, c.total,
                   p.nombre_empresa AS proveedor,
                   COUNT(dc.id_detalle) AS partidas,
                   COALESCE(SUM(dc.cantidad), 0) AS unidades
            FROM compras c
            LEFT JOIN proveedores p ON c.id_proveedor = p.id_proveedor
            LEFT JOIN detalle_compras dc ON c.id_compra = dc.id_compra
            GROUP BY c.id_compra, c.fecha_compra, c.total, p.nombre_empresa
            ORDER BY c.fecha_compra DESC, c.id_compra DESC
            """
        )
        lista_compras = cur.fetchall()
        total_acumulado = sum((x["total"] or Decimal("0.00")) for x in lista_compras)
    except Error as e:
        flash(f"Error al consultar compras: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "compras.html",
        proveedores=proveedores,
        materiales=materiales,
        lista_compras=lista_compras,
        total_acumulado=total_acumulado,
    )


@app.route("/compras/<int:id_compra>")
@login_required
def compra_detalle(id_compra):
    conn = None
    cur = None
    compra = None
    detalles = []

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute(
            """
            SELECT c.id_compra, c.fecha_compra, c.total,
                   p.nombre_empresa AS proveedor, p.contacto, p.telefono, p.correo, p.direccion
            FROM compras c
            LEFT JOIN proveedores p ON c.id_proveedor = p.id_proveedor
            WHERE c.id_compra = %s
            """,
            (id_compra,),
        )
        compra = cur.fetchone()
        if not compra:
            flash("Compra no encontrada.", "warning")
            return redirect(url_for("compras"))

        cur.execute(
            """
            SELECT dc.id_detalle, dc.cantidad, dc.precio_unitario, dc.subtotal,
                   m.nombre_material, m.unidad_medida
            FROM detalle_compras dc
            INNER JOIN materiales m ON dc.id_material = m.id_material
            WHERE dc.id_compra = %s
            ORDER BY dc.id_detalle
            """,
            (id_compra,),
        )
        detalles = cur.fetchall()
    except Error as e:
        flash(f"Error al obtener detalle: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template("compra_detalle.html", compra=compra, detalles=detalles)


@app.route("/ventas", methods=["GET", "POST"])
@login_required
def ventas():
    conn = None
    cur = None

    if request.method == "POST":
        id_cliente = request.form.get("id_cliente", type=int)
        mod_ids = request.form.getlist("id_modelo[]")
        cants = request.form.getlist("cantidad[]")
        precios = request.form.getlist("precio_unitario[]")

        lineas = []
        total = Decimal("0.00")

        try:
            if not id_cliente:
                raise ValueError("Selecciona un cliente.")

            for m_id, cant, precio in zip(mod_ids, cants, precios):
                if not m_id or not cant or not precio:
                    continue
                m_int = int(m_id)
                c_int = int(cant)
                p_dec = Decimal(str(precio))
                if c_int <= 0 or p_dec < 0:
                    raise ValueError("Cantidad debe ser mayor a 0 y precio no negativo.")
                sub = (Decimal(c_int) * p_dec).quantize(Decimal("0.01"))
                total += sub
                lineas.append((m_int, c_int, p_dec, sub))

            if not lineas:
                raise ValueError("Agrega al menos un modelo de tarima a la venta.")

            conn = get_conn()
            cur = conn.cursor(dictionary=True)

            # Validar existencias en inventario_tarimas y descontar
            for m_int, c_int, p_dec, sub in lineas:
                cur.execute(
                    "SELECT COALESCE(existencias, 0) AS existencias FROM inventario_tarimas WHERE id_modelo = %s",
                    (m_int,),
                )
                inv = cur.fetchone()
                disp = inv["existencias"] if inv else 0
                if disp < c_int:
                    raise ValueError(
                        f"Existencias insuficientes para modelo #{m_int} (disponibles: {disp}, solicitadas: {c_int})."
                    )

            cur.execute(
                "INSERT INTO ventas (id_cliente, total) VALUES (%s, %s)",
                (id_cliente, total),
            )
            id_venta = cur.lastrowid

            for m_int, c_int, p_dec, sub in lineas:
                cur.execute(
                    """
                    INSERT INTO detalle_ventas (id_venta, id_modelo, cantidad, precio_unitario, subtotal)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (id_venta, m_int, c_int, p_dec, sub),
                )
                cur.execute(
                    """
                    UPDATE inventario_tarimas
                    SET existencias = existencias - %s
                    WHERE id_modelo = %s
                    """,
                    (c_int, m_int),
                )

            conn.commit()
            flash(f"Venta #{id_venta} registrada por ${total:,.2f}.", "success")
            return redirect(url_for("venta_detalle", id_venta=id_venta))
        except (ValueError, Error) as e:
            if conn:
                conn.rollback()
            flash(f"No se pudo registrar la venta: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    clientes = []
    modelos = []
    lista_ventas = []
    total_ventas = Decimal("0.00")

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT id_cliente, nombre, empresa FROM clientes ORDER BY nombre")
        clientes = cur.fetchall()

        cur.execute(
            """
            SELECT mt.id_modelo, mt.nombre_modelo, mt.precio_venta,
                   COALESCE(it.existencias, 0) AS existencias
            FROM modelos_tarima mt
            LEFT JOIN inventario_tarimas it ON mt.id_modelo = it.id_modelo
            ORDER BY mt.id_modelo
            """
        )
        modelos = cur.fetchall()

        cur.execute(
            """
            SELECT v.id_venta, v.fecha_venta, v.total,
                   cl.nombre AS cliente, cl.empresa,
                   COUNT(dv.id_detalle) AS partidas,
                   COALESCE(SUM(dv.cantidad), 0) AS unidades
            FROM ventas v
            LEFT JOIN clientes cl ON v.id_cliente = cl.id_cliente
            LEFT JOIN detalle_ventas dv ON v.id_venta = dv.id_venta
            GROUP BY v.id_venta, v.fecha_venta, v.total, cl.nombre, cl.empresa
            ORDER BY v.fecha_venta DESC, v.id_venta DESC
            """
        )
        lista_ventas = cur.fetchall()
        total_ventas = sum((x["total"] or Decimal("0.00")) for x in lista_ventas)
    except Error as e:
        flash(f"Error al consultar ventas: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "ventas.html",
        clientes=clientes,
        modelos=modelos,
        lista_ventas=lista_ventas,
        total_ventas=total_ventas,
    )


@app.route("/ventas/<int:id_venta>")
@login_required
def venta_detalle(id_venta):
    conn = None
    cur = None
    venta = None
    detalles = []

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute(
            """
            SELECT v.id_venta, v.fecha_venta, v.total,
                   cl.nombre AS cliente, cl.empresa, cl.telefono, cl.correo, cl.direccion
            FROM ventas v
            LEFT JOIN clientes cl ON v.id_cliente = cl.id_cliente
            WHERE v.id_venta = %s
            """,
            (id_venta,),
        )
        venta = cur.fetchone()
        if not venta:
            flash("Venta no encontrada.", "warning")
            return redirect(url_for("ventas"))

        cur.execute(
            """
            SELECT dv.id_detalle, dv.cantidad, dv.precio_unitario, dv.subtotal,
                   mt.nombre_modelo
            FROM detalle_ventas dv
            INNER JOIN modelos_tarima mt ON dv.id_modelo = mt.id_modelo
            WHERE dv.id_venta = %s
            ORDER BY dv.id_detalle
            """,
            (id_venta,),
        )
        detalles = cur.fetchall()
    except Error as e:
        flash(f"Error al cargar detalle de venta: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template("venta_detalle.html", venta=venta, detalles=detalles)


@app.route("/produccion", methods=["GET", "POST"])
@login_required
def produccion():
    conn = None
    cur = None

    if request.method == "POST":
        id_modelo = request.form.get("id_modelo", type=int)
        cantidad = request.form.get("cantidad", type=int)
        id_empleado = request.form.get("id_empleado", type=int)
        sp_elegido = request.form.get("sp", "sp_registrar_produccion")
        if sp_elegido not in ("sp_registrar_produccion", "sp_producir_tarimas"):
            sp_elegido = "sp_registrar_produccion"

        try:
            if not id_modelo or not id_empleado or not cantidad or cantidad <= 0:
                raise ValueError("Completa modelo, empleado y cantidad mayor a 0.")

            conn = get_conn()
            cur = conn.cursor()
            cur.callproc(sp_elegido, [id_modelo, cantidad, id_empleado])
            conn.commit()
            flash(f"Producción registrada con {sp_elegido}.", "success")
            return redirect(url_for("produccion"))
        except (ValueError, Error) as e:
            if conn:
                conn.rollback()
            flash(f"Error al registrar producción: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    modelos = []
    empleados = []
    historial = []
    inventario_tarimas = []

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT id_modelo, nombre_modelo, precio_venta FROM modelos_tarima ORDER BY id_modelo")
        modelos = cur.fetchall()

        cur.execute(
            """
            SELECT id_empleado,
                   CONCAT(nombre, ' ', COALESCE(apellido_paterno, ''), ' ', COALESCE(apellido_materno, '')) AS nombre_completo,
                   puesto
            FROM empleados
            WHERE estado = 'ACTIVO'
            ORDER BY id_empleado
            """
        )
        empleados = cur.fetchall()

        cur.execute("SELECT * FROM vw_inventario_general ORDER BY id_modelo")
        inventario_tarimas = cur.fetchall()

        cur.execute(
            """
            SELECT pr.id_produccion, pr.fecha_produccion, pr.cantidad_producida,
                   mt.nombre_modelo,
                   CONCAT(e.nombre, ' ', COALESCE(e.apellido_paterno, '')) AS empleado
            FROM produccion pr
            LEFT JOIN modelos_tarima mt ON pr.id_modelo = mt.id_modelo
            LEFT JOIN empleados e ON pr.id_empleado = e.id_empleado
            ORDER BY pr.fecha_produccion DESC, pr.id_produccion DESC
            LIMIT 25
            """
        )
        historial = cur.fetchall()
    except Error as e:
        flash(f"Error al cargar producción: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "produccion.html",
        modelos=modelos,
        empleados=empleados,
        historial=historial,
        inventario_tarimas=inventario_tarimas,
    )


@app.route("/modelos", methods=["GET", "POST"])
@login_required
def modelos():
    conn = None
    cur = None

    if request.method == "POST":
        accion = request.form.get("accion")
        try:
            conn = get_conn()
            cur = conn.cursor()

            if accion == "crear_modelo":
                nombre = request.form.get("nombre_modelo", "").strip()
                desc = request.form.get("descripcion", "").strip()
                precio = Decimal(str(request.form.get("precio_venta", "0")))
                if not nombre or precio < 0:
                    raise ValueError("Nombre y precio válido requeridos.")
                cur.execute(
                    "INSERT INTO modelos_tarima (nombre_modelo, descripcion, precio_venta) VALUES (%s, %s, %s)",
                    (nombre, desc, precio),
                )
                id_nuevo = cur.lastrowid
                cur.execute(
                    "INSERT IGNORE INTO inventario_tarimas (id_modelo, existencias) VALUES (%s, 0)",
                    (id_nuevo,),
                )
                conn.commit()
                flash("Modelo de tarima agregado.", "success")

            elif accion == "agregar_receta":
                id_modelo = request.form.get("id_modelo", type=int)
                id_material = request.form.get("id_material", type=int)
                cant_req = Decimal(str(request.form.get("cantidad_requerida", "0")))
                if not id_modelo or not id_material or cant_req <= 0:
                    raise ValueError("Datos de receta inválidos.")
                cur.execute(
                    """
                    INSERT INTO receta_tarima (id_modelo, id_material, cantidad_requerida)
                    VALUES (%s, %s, %s)
                    """,
                    (id_modelo, id_material, cant_req),
                )
                conn.commit()
                flash("Material agregado a la receta de tarima.", "success")

            elif accion == "crear_material":
                nombre_m = request.form.get("nombre_material", "").strip()
                unidad = request.form.get("unidad_medida", "").strip()
                stock = Decimal(str(request.form.get("stock", "0")))
                stock_min = Decimal(str(request.form.get("stock_minimo", "0")))
                costo = Decimal(str(request.form.get("costo_unitario", "0")))
                if not nombre_m or not unidad:
                    raise ValueError("Nombre y unidad de medida requeridos.")
                cur.execute(
                    """
                    INSERT INTO materiales (nombre_material, unidad_medida, stock, stock_minimo, costo_unitario)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (nombre_m, unidad, stock, stock_min, costo),
                )
                conn.commit()
                flash("Material registrado.", "success")

            return redirect(url_for("modelos"))
        except (ValueError, Error) as e:
            if conn:
                conn.rollback()
            flash(f"Error: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    lista_modelos = []
    materiales = []
    recetas = []

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)

        cur.execute("SELECT * FROM vw_resumen_empresa ORDER BY id_modelo")
        lista_modelos = cur.fetchall()

        cur.execute("SELECT * FROM materiales ORDER BY id_material")
        materiales = cur.fetchall()

        cur.execute(
            """
            SELECT rt.id_receta, mt.nombre_modelo, m.nombre_material, m.unidad_medida, rt.cantidad_requerida
            FROM receta_tarima rt
            INNER JOIN modelos_tarima mt ON rt.id_modelo = mt.id_modelo
            INNER JOIN materiales m ON rt.id_material = m.id_material
            ORDER BY mt.id_modelo, rt.id_receta
            """
        )
        recetas = cur.fetchall()
    except Error as e:
        flash(f"Error al cargar modelos y materiales: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "modelos.html",
        lista_modelos=lista_modelos,
        materiales=materiales,
        recetas=recetas,
    )


@app.route("/catalogos", methods=["GET", "POST"])
@login_required
def catalogos():
    conn = None
    cur = None

    if request.method == "POST":
        tipo = request.form.get("tipo")
        try:
            conn = get_conn()
            cur = conn.cursor()

            if tipo == "cliente":
                cur.execute(
                    """
                    INSERT INTO clientes (nombre, empresa, telefono, correo, direccion)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        request.form.get("nombre", "").strip(),
                        request.form.get("empresa", "").strip(),
                        request.form.get("telefono", "").strip(),
                        request.form.get("correo", "").strip(),
                        request.form.get("direccion", "").strip(),
                    ),
                )
                flash("Cliente registrado.", "success")

            elif tipo == "proveedor":
                cur.execute(
                    """
                    INSERT INTO proveedores (nombre_empresa, contacto, telefono, correo, direccion)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        request.form.get("nombre_empresa", "").strip(),
                        request.form.get("contacto", "").strip(),
                        request.form.get("telefono", "").strip(),
                        request.form.get("correo", "").strip(),
                        request.form.get("direccion", "").strip(),
                    ),
                )
                flash("Proveedor registrado.", "success")

            elif tipo == "empleado":
                cur.execute(
                    """
                    INSERT INTO empleados (nombre, apellido_paterno, apellido_materno, telefono, direccion, salario, puesto, fecha_ingreso, estado)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        request.form.get("nombre", "").strip(),
                        request.form.get("apellido_paterno", "").strip(),
                        request.form.get("apellido_materno", "").strip(),
                        request.form.get("telefono", "").strip(),
                        request.form.get("direccion", "").strip(),
                        Decimal(str(request.form.get("salario", "0"))),
                        request.form.get("puesto", "").strip(),
                        request.form.get("fecha_ingreso") or None,
                        request.form.get("estado", "ACTIVO"),
                    ),
                )
                flash("Empleado registrado.", "success")

            conn.commit()
            return redirect(url_for("catalogos"))
        except (ValueError, Error) as e:
            if conn:
                conn.rollback()
            flash(f"Error al guardar registro: {e}", "danger")
        finally:
            if cur:
                cur.close()
            if conn and conn.is_connected():
                conn.close()

    clientes = []
    proveedores = []
    empleados = []

    try:
        conn = get_conn()
        cur = conn.cursor(dictionary=True)
        cur.execute("SELECT * FROM clientes ORDER BY id_cliente DESC")
        clientes = cur.fetchall()
        cur.execute("SELECT * FROM proveedores ORDER BY id_proveedor DESC")
        proveedores = cur.fetchall()
        cur.execute("SELECT * FROM empleados ORDER BY id_empleado DESC")
        empleados = cur.fetchall()
    except Error as e:
        flash(f"Error al cargar catálogos: {e}", "danger")
    finally:
        if cur:
            cur.close()
        if conn and conn.is_connected():
            conn.close()

    return render_template(
        "catalogos.html",
        clientes=clientes,
        proveedores=proveedores,
        empleados=empleados,
    )


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=True)