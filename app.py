
from flask import Flask, render_template, request, redirect, url_for, flash, session
import mysql.connector
from dotenv import load_dotenv
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from pathlib import Path
import os
import uuid


# PROJECT CONFIGURATION
BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

app = Flask(__name__)

app.secret_key = os.getenv(
    "SECRET_KEY",
    "farmconnect-local-development-key"
)

UPLOAD_FOLDER = BASE_DIR / "static" / "images"
UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

app.config["UPLOAD_FOLDER"] = str(UPLOAD_FOLDER)
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024


def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


# DATABASE CONNECTION
def get_db_connection():
    try:
        db_config = {
            "host": os.getenv("DB_HOST"),
            "port": int(os.getenv("DB_PORT", "3306")),
            "user": os.getenv("DB_USER"),
            "password": os.getenv("DB_PASSWORD"),
            "database": os.getenv("DB_NAME", "farmconnect_db")
        }

        ssl_ca = os.getenv("DB_SSL_CA")

        if ssl_ca:
            db_config["ssl_ca"] = ssl_ca
            db_config["ssl_verify_cert"] = True
            db_config["ssl_verify_identity"] = True

        connection = mysql.connector.connect(**db_config)
        return connection

    except mysql.connector.Error as err:
        print("Database connection error:", err)
        return None


# ROLE CHECKS
def is_farmer():
    return (
        "user_id" in session
        and session.get("role") in ["farmer", "both"]
    )


def is_buyer():
    return (
        "user_id" in session
        and session.get("role") in ["buyer", "both"]
    )


def get_cart():
    """Return the signed-in buyer's cart as {product_id: quantity}."""
    raw_cart = session.get("cart", {})
    cart = {}
    for key, value in raw_cart.items():
        try:
            product_id = int(key)
            quantity = float(value)
            if product_id > 0 and quantity > 0:
                cart[str(product_id)] = quantity
        except (TypeError, ValueError):
            continue
    return cart


# HOME
@app.route("/")
def home():
    return render_template("index.html")


# DATABASE TEST
@app.route("/db-test")
def db_test():
    try:
        connection = get_db_connection()
        connection.close()
        return "Database connected successfully!"

    except mysql.connector.Error as error:
        return f"Database connection failed: {error}"


# REGISTRATION
@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":

        full_name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "")

        if (
            not full_name
            or not email
            or not password
            or role not in ["farmer", "buyer", "both"]
        ):
            flash("Please fill in all required fields correctly.", "error")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("register"))

        hashed_password = generate_password_hash(password)
        connection = None

        try:
            connection = get_db_connection()
            cursor = connection.cursor()

            cursor.execute(
                """
                INSERT INTO users
                (full_name, email, phone, password, role)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (full_name, email, phone, hashed_password, role)
            )

            user_id = cursor.lastrowid

            if role in ["farmer", "both"]:
                cursor.execute(
                    "INSERT INTO farmer_profiles (user_id) VALUES (%s)",
                    (user_id,)
                )

            if role in ["buyer", "both"]:
                cursor.execute(
                    "INSERT INTO buyer_profiles (user_id) VALUES (%s)",
                    (user_id,)
                )

            connection.commit()
            cursor.close()
            connection.close()

            flash("Registration successful! Please log in.", "success")
            return redirect(url_for("login"))

        except mysql.connector.Error as error:
            if connection and connection.is_connected():
                connection.rollback()
                connection.close()

            if error.errno == 1062:
                flash("This email is already registered.", "error")
            else:
                flash(f"Registration failed: {error}", "error")

            return redirect(url_for("register"))

    return render_template("register.html")


# LOGIN
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":

        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")

        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            "SELECT * FROM users WHERE email = %s",
            (email,)
        )

        user = cursor.fetchone()

        cursor.close()
        connection.close()

        if user and check_password_hash(user["password"], password):

            session.clear()
            session["user_id"] = user["user_id"]
            session["full_name"] = user["full_name"]
            session["role"] = user["role"]

            if user["role"] in ["farmer", "both"]:
                return redirect(url_for("farmer_dashboard"), code=303)

            return redirect(url_for("buyer_dashboard"), code=303)

        flash("Invalid email or password.", "error")
        return redirect(url_for("login"))

    return render_template("login.html")


# FARMER DASHBOARD
@app.route("/farmer-dashboard")
def farmer_dashboard():
    if not is_farmer():
        flash("Please log in as a farmer.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        farmer_id = session["user_id"]

        cursor.execute(
            "SELECT COUNT(*) AS product_count FROM products WHERE farmer_id = %s",
            (farmer_id,)
        )
        product_count = cursor.fetchone()["product_count"] or 0

        cursor.execute(
            "SELECT COUNT(*) AS order_count FROM orders WHERE farmer_id = %s",
            (farmer_id,)
        )
        order_count = cursor.fetchone()["order_count"] or 0

        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_product_count,
                COALESCE(SUM(CASE
                    WHEN quantity <= 0 THEN 1 ELSE 0
                END), 0) AS out_of_stock_count,
                COALESCE(SUM(CASE
                    WHEN quantity > 0 AND availability_status = 'available'
                    THEN 1 ELSE 0
                END), 0) AS available_product_count,
                COALESCE(SUM(CASE
                    WHEN quantity > 0 AND availability_status = 'temporarily_unavailable'
                    THEN 1 ELSE 0
                END), 0) AS temporarily_unavailable_count
            FROM products
            WHERE farmer_id = %s
            """,
            (farmer_id,)
        )
        stock_summary = cursor.fetchone() or {}

        return render_template(
            "farmer_dashboard.html",
            farmer_name=session["full_name"],
            product_count=product_count,
            order_count=order_count,
            total_product_count=stock_summary.get("total_product_count", 0) or 0,
            available_product_count=stock_summary.get("available_product_count", 0) or 0,
            temporarily_unavailable_count=stock_summary.get("temporarily_unavailable_count", 0) or 0,
            out_of_stock_count=stock_summary.get("out_of_stock_count", 0) or 0
        )

    except mysql.connector.Error as error:
        flash(f"Could not load dashboard: {error}", "error")
        return redirect(url_for("login"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# ADD PRODUCT WITH IMAGE UPLOAD
@app.route("/add-product", methods=["GET", "POST"])
def add_product():
    if not is_farmer():
        flash("Please log in as a farmer to add products.", "error")
        return redirect(url_for("login"))

    if request.method == "POST":

        product_name = request.form.get("product_name", "").strip()
        category_id = request.form.get("category_id", "")
        price = request.form.get("price", "")
        quantity = request.form.get("quantity", "")
        unit = request.form.get("unit", "")
        location = request.form.get("location", "").strip()
        description = request.form.get("description", "").strip()

        uploaded_file = request.files.get("product_image")
        image_filename = None
        saved_image_path = None
        connection = None

        try:
            category_id = int(category_id)
            price = float(price)
            quantity = float(quantity)

            if (
                not product_name
                or price <= 0
                or quantity <= 0
                or not unit
                or not location
            ):
                raise ValueError("Invalid product details.")

            if uploaded_file and uploaded_file.filename:

                if not allowed_file(uploaded_file.filename):
                    flash(
                        "Invalid image format. Use JPG, JPEG, PNG, or WEBP.",
                        "error"
                    )
                    return redirect(url_for("add_product"))

                original_filename = secure_filename(uploaded_file.filename)
                extension = Path(original_filename).suffix.lower()

                image_filename = f"product_{uuid.uuid4().hex}{extension}"
                saved_image_path = UPLOAD_FOLDER / image_filename

                uploaded_file.save(str(saved_image_path))

            connection = get_db_connection()
            cursor = connection.cursor()

            cursor.execute(
                """
                INSERT INTO products
                (farmer_id, category_id, product_name, description,
                 price, quantity, unit, location, image)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    session["user_id"],
                    category_id,
                    product_name,
                    description,
                    price,
                    quantity,
                    unit,
                    location,
                    image_filename
                )
            )

            connection.commit()
            cursor.close()
            connection.close()

            flash("Product added successfully!", "success")
            return redirect(url_for("farmer_dashboard"))

        except (ValueError, TypeError):
            if saved_image_path and saved_image_path.exists():
                saved_image_path.unlink()

            flash("Please enter valid product details.", "error")

        except (mysql.connector.Error, OSError) as error:
            if connection and connection.is_connected():
                connection.rollback()
                connection.close()

            if saved_image_path and saved_image_path.exists():
                saved_image_path.unlink()

            flash(f"Could not add product: {error}", "error")

    return render_template("add_product.html")


# MY PRODUCTS
@app.route("/my-products")
def my_products():
    if not is_farmer():
        flash("Please log in as a farmer.", "error")
        return redirect(url_for("login"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    cursor.execute(
        """
        SELECT
            p.product_id,
            p.product_name,
            p.price,
            p.quantity,
            p.unit,
            p.location,
            p.image,
            p.availability_status,
            c.category_name
        FROM products p
        JOIN categories c ON p.category_id = c.category_id
        WHERE p.farmer_id = %s
        ORDER BY p.created_at DESC
        """,
        (session["user_id"],)
    )

    products = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template("my_products.html", products=products)


# EDIT PRODUCT WITH OPTIONAL IMAGE REPLACEMENT
@app.route("/edit-product/<int:product_id>", methods=["GET", "POST"])
def edit_product(product_id):
    if not is_farmer():
        flash("Please log in as a farmer.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None
    new_image_path = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT *
            FROM products
            WHERE product_id = %s AND farmer_id = %s
            """,
            (product_id, session["user_id"])
        )
        product = cursor.fetchone()

        if not product:
            flash("Product not found or you cannot edit it.", "error")
            return redirect(url_for("my_products"))

        cursor.execute("SELECT * FROM categories ORDER BY category_name")
        categories = cursor.fetchall()

        if request.method == "POST":
            product_name = request.form.get("product_name", "").strip()
            category_id = request.form.get("category_id", "")
            price = request.form.get("price", "")
            quantity = request.form.get("quantity", "")
            unit = request.form.get("unit", "").strip()
            location = request.form.get("location", "").strip()
            description = request.form.get("description", "").strip()
            availability_status = request.form.get(
                "availability_status", product.get("availability_status", "available")
            ).strip().lower()
            uploaded_file = request.files.get("product_image")

            try:
                category_id = int(category_id)
                price = float(price)
                quantity = float(quantity)

                if (
                    not product_name
                    or price <= 0
                    or quantity <= 0
                    or not unit
                    or not location
                    or availability_status not in ["available", "temporarily_unavailable"]
                ):
                    raise ValueError

                image_filename = product.get("image")

                if uploaded_file and uploaded_file.filename:
                    if not allowed_file(uploaded_file.filename):
                        flash(
                            "Invalid image format. Use JPG, JPEG, PNG, or WEBP.",
                            "error"
                        )
                        return render_template(
                            "edit_product.html",
                            product=product,
                            categories=categories
                        )

                    original_filename = secure_filename(uploaded_file.filename)
                    extension = Path(original_filename).suffix.lower()
                    image_filename = f"product_{uuid.uuid4().hex}{extension}"
                    new_image_path = UPLOAD_FOLDER / image_filename
                    uploaded_file.save(str(new_image_path))

                cursor.execute(
                    """
                    UPDATE products
                    SET product_name = %s,
                        category_id = %s,
                        price = %s,
                        quantity = %s,
                        unit = %s,
                        location = %s,
                        description = %s,
                        image = %s,
                        availability_status = %s
                    WHERE product_id = %s AND farmer_id = %s
                    """,
                    (
                        product_name,
                        category_id,
                        price,
                        quantity,
                        unit,
                        location,
                        description,
                        image_filename,
                        availability_status,
                        product_id,
                        session["user_id"]
                    )
                )

                connection.commit()

                old_image = product.get("image")
                if new_image_path and old_image:
                    old_image_path = UPLOAD_FOLDER / old_image
                    if old_image_path.exists():
                        old_image_path.unlink()

                flash("Product updated successfully!", "success")
                return redirect(url_for("my_products"))

            except (ValueError, TypeError):
                if new_image_path and new_image_path.exists():
                    new_image_path.unlink()
                flash("Please enter valid product details.", "error")

            except (mysql.connector.Error, OSError) as error:
                connection.rollback()
                if new_image_path and new_image_path.exists():
                    new_image_path.unlink()
                flash(f"Could not update product: {error}", "error")

        return render_template(
            "edit_product.html",
            product=product,
            categories=categories
        )

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Database error: {error}", "error")
        return redirect(url_for("my_products"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# DELETE PRODUCT
@app.route("/delete-product/<int:product_id>", methods=["POST"])
def delete_product(product_id):
    if not is_farmer():
        flash("Please log in as a farmer.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor()

        # Confirm that this product belongs to the signed-in farmer.
        cursor.execute(
            """
            SELECT image
            FROM products
            WHERE product_id = %s AND farmer_id = %s
            """,
            (product_id, session["user_id"])
        )
        result = cursor.fetchone()

        if not result:
            flash("Product not found or you cannot delete it.", "error")
            return redirect(url_for("my_products"))

        image_filename = result[0]

        # Preserve products that are part of previous orders. Deleting them
        # would break order history and may violate database foreign keys.
        cursor.execute(
            "SELECT COUNT(*) FROM order_items WHERE product_id = %s",
            (product_id,)
        )
        order_reference_count = cursor.fetchone()[0]

        cursor.execute(
            "SELECT COUNT(*) FROM product_reviews WHERE product_id = %s",
            (product_id,)
        )
        review_reference_count = cursor.fetchone()[0]

        if order_reference_count > 0 or review_reference_count > 0:
            flash(
                "This product is linked to previous orders or reviews, so it "
                "cannot be permanently deleted. Edit the product and set it "
                "to Temporarily Unavailable if you no longer want buyers to order it.",
                "warning"
            )
            return redirect(url_for("my_products"))

        cursor.execute(
            """
            DELETE FROM products
            WHERE product_id = %s AND farmer_id = %s
            """,
            (product_id, session["user_id"])
        )
        deleted_count = cursor.rowcount
        connection.commit()

        if deleted_count and image_filename:
            image_path = UPLOAD_FOLDER / image_filename
            if image_path.exists():
                image_path.unlink()

        if deleted_count:
            flash("Product deleted successfully!", "success")
        else:
            flash("Product not found or you cannot delete it.", "error")

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(
            "The product could not be deleted because it is used by existing "
            "records. Its order history has been kept safe.",
            "warning"
        )

    except OSError:
        flash(
            "The product was processed, but its image file could not be removed.",
            "warning"
        )

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()

    return redirect(url_for("my_products"))


# FARMER SALES REPORT
@app.route("/sales-report")
def sales_report():
    if not is_farmer():
        flash("Please log in as a farmer to view your sales report.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        farmer_id = session["user_id"]

        cursor.execute(
            "SELECT COUNT(*) AS total_orders FROM orders WHERE farmer_id = %s",
            (farmer_id,)
        )
        total_orders = cursor.fetchone()["total_orders"] or 0

        cursor.execute(
            """
            SELECT COUNT(*) AS completed_orders
            FROM orders
            WHERE farmer_id = %s AND order_status = 'completed'
            """,
            (farmer_id,)
        )
        completed_orders = cursor.fetchone()["completed_orders"] or 0

        cursor.execute(
            """
            SELECT
                COALESCE(SUM(oi.quantity * oi.unit_price), 0) AS total_revenue,
                COALESCE(SUM(oi.quantity), 0) AS total_products_sold
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            WHERE o.farmer_id = %s AND o.order_status = 'completed'
            """,
            (farmer_id,)
        )
        sales_totals = cursor.fetchone()
        total_revenue = sales_totals["total_revenue"] or 0
        total_products_sold = sales_totals["total_products_sold"] or 0

        cursor.execute(
            """
            SELECT
                p.product_name,
                SUM(oi.quantity) AS total_quantity,
                SUM(oi.quantity * oi.unit_price) AS total_revenue
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            JOIN products p ON p.product_id = oi.product_id
            WHERE o.farmer_id = %s AND o.order_status = 'completed'
            GROUP BY p.product_id, p.product_name
            ORDER BY total_quantity DESC, total_revenue DESC
            LIMIT 10
            """,
            (farmer_id,)
        )
        top_products = cursor.fetchall()

        cursor.execute(
            """
            SELECT
                o.order_id,
                u.full_name AS buyer_name,
                p.product_name,
                oi.quantity,
                oi.unit_price,
                (oi.quantity * oi.unit_price) AS line_total,
                o.order_date
            FROM orders o
            JOIN users u ON u.user_id = o.buyer_id
            JOIN order_items oi ON oi.order_id = o.order_id
            JOIN products p ON p.product_id = oi.product_id
            WHERE o.farmer_id = %s AND o.order_status = 'completed'
            ORDER BY o.order_date DESC, o.order_id DESC
            LIMIT 10
            """,
            (farmer_id,)
        )
        recent_sales = cursor.fetchall()

        return render_template(
            "sales_report.html",
            total_orders=total_orders,
            completed_orders=completed_orders,
            total_revenue=total_revenue,
            total_products_sold=total_products_sold,
            top_products=top_products,
            recent_sales=recent_sales
        )

    except mysql.connector.Error as error:
        flash(f"Could not load sales report: {error}", "error")
        return redirect(url_for("farmer_dashboard"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# PRODUCT DETAILS PAGE
@app.route("/product/<int:product_id>")
def product_detail(product_id):
    if not is_buyer():
        flash("Please log in as a buyer to view product details.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                p.product_id,
                p.farmer_id,
                p.product_name,
                p.description,
                p.price,
                p.quantity,
                p.unit,
                p.location,
                p.image,
                p.availability_status,
                c.category_name,
                u.full_name AS farmer_name,
                fp.farm_name,
                fp.location AS farmer_location
            FROM products p
            JOIN categories c ON p.category_id = c.category_id
            JOIN users u ON p.farmer_id = u.user_id
            LEFT JOIN farmer_profiles fp ON fp.user_id = u.user_id
            WHERE p.product_id = %s
            """,
            (product_id,)
        )
        product = cursor.fetchone()

        if not product:
            flash("Product not found.", "error")
            return redirect(url_for("marketplace"))

        cursor.execute(
            """
            SELECT pr.rating, pr.review_text, pr.created_at, u.full_name AS buyer_name
            FROM product_reviews pr
            JOIN users u ON pr.buyer_id = u.user_id
            WHERE pr.product_id = %s
            ORDER BY pr.created_at DESC, pr.review_id DESC
            """,
            (product_id,)
        )
        reviews = cursor.fetchall()

        cursor.execute(
            """
            SELECT ROUND(AVG(rating), 1) AS average_rating, COUNT(*) AS review_count
            FROM product_reviews
            WHERE product_id = %s
            """,
            (product_id,)
        )
        rating_summary = cursor.fetchone()

        cursor.execute(
            """
            SELECT o.order_id, o.order_date
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            LEFT JOIN product_reviews pr
                ON pr.order_id = o.order_id
                AND pr.product_id = oi.product_id
                AND pr.buyer_id = o.buyer_id
            WHERE o.buyer_id = %s
              AND oi.product_id = %s
              AND o.order_status = 'completed'
              AND pr.review_id IS NULL
            ORDER BY o.order_date DESC, o.order_id DESC
            """,
            (session["user_id"], product_id)
        )
        reviewable_orders = cursor.fetchall()

        return render_template(
            "product_detail.html",
            product=product,
            reviews=reviews,
            rating_summary=rating_summary,
            reviewable_orders=reviewable_orders
        )

    except mysql.connector.Error as error:
        flash(f"Could not load product details: {error}", "error")
        return redirect(url_for("marketplace"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# PLACE BUYER ORDER FOR ONE PRODUCT
@app.route("/place-order/<int:product_id>", methods=["POST"])
def place_order(product_id):
    if not is_buyer():
        flash("Please log in as a buyer to place an order.", "error")
        return redirect(url_for("login"))

    try:
        requested_quantity = float(request.form.get("quantity", ""))
        if requested_quantity <= 0:
            raise ValueError
    except (ValueError, TypeError):
        flash("Please enter a valid quantity greater than zero.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        connection.start_transaction()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """SELECT product_id, farmer_id, price, quantity, availability_status
               FROM products WHERE product_id = %s FOR UPDATE""",
            (product_id,)
        )
        product = cursor.fetchone()

        if not product:
            connection.rollback()
            flash("This product is no longer available.", "error")
            return redirect(url_for("marketplace"))

        if product["availability_status"] != "available" or float(product["quantity"]) <= 0:
            connection.rollback()
            flash("This product is currently unavailable.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        if product["farmer_id"] == session["user_id"]:
            connection.rollback()
            flash("You cannot order your own product.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        if requested_quantity > float(product["quantity"]):
            connection.rollback()
            flash(f"Only {product['quantity']} units are available.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        total_amount = round(requested_quantity * float(product["price"]), 2)

        cursor.execute(
            """SELECT u.phone, bp.address, bp.city
               FROM users u
               LEFT JOIN buyer_profiles bp ON bp.user_id = u.user_id
               WHERE u.user_id = %s""",
            (session["user_id"],)
        )
        buyer_info = cursor.fetchone() or {}
        delivery_address = request.form.get("delivery_address", "").strip()
        if not delivery_address:
            delivery_address = ", ".join(
                part for part in [buyer_info.get("address"), buyer_info.get("city")] if part
            )
        buyer_phone = request.form.get("buyer_phone", "").strip() or (buyer_info.get("phone") or "")
        fulfillment_method = request.form.get("fulfillment_method", "delivery").strip().lower()
        if fulfillment_method not in ["delivery", "pickup"]:
            fulfillment_method = "delivery"

        cursor.execute(
            """INSERT INTO orders
               (buyer_id, farmer_id, total_amount, order_status,
                delivery_address, buyer_phone, fulfillment_method, delivery_status)
               VALUES (%s, %s, %s, 'pending', %s, %s, %s, 'pending')""",
            (session["user_id"], product["farmer_id"], total_amount,
             delivery_address or None, buyer_phone or None, fulfillment_method)
        )
        order_id = cursor.lastrowid

        cursor.execute(
            """INSERT INTO order_items
               (order_id, product_id, quantity, unit_price)
               VALUES (%s, %s, %s, %s)""",
            (order_id, product_id, requested_quantity, product["price"])
        )

        cursor.execute(
            """UPDATE products SET quantity = quantity - %s
               WHERE product_id = %s AND quantity >= %s""",
            (requested_quantity, product_id, requested_quantity)
        )
        if cursor.rowcount != 1:
            connection.rollback()
            flash("Available stock changed. Please try again.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        connection.commit()
        flash(
            f"Order #{order_id} placed successfully! Total: ₹{total_amount:.2f}.",
            "success"
        )
        return redirect(url_for("product_detail", product_id=product_id))

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not place your order: {error}", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# SHOPPING CART: ADD PRODUCT
@app.route("/cart/add/<int:product_id>", methods=["POST"])
def add_to_cart(product_id):
    if not is_buyer():
        flash("Please log in as a buyer to use the cart.", "error")
        return redirect(url_for("login"))

    try:
        quantity = float(request.form.get("quantity", "1"))
        if quantity <= 0:
            raise ValueError
    except (TypeError, ValueError):
        flash("Enter a valid quantity greater than zero.", "error")
        return redirect(url_for("marketplace"))

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)
    try:
        cursor.execute(
            "SELECT product_id, farmer_id, quantity, availability_status FROM products WHERE product_id = %s",
            (product_id,)
        )
        product = cursor.fetchone()
        if not product or product["availability_status"] != "available" or float(product["quantity"]) <= 0:
            flash("This product is currently unavailable.", "error")
            return redirect(url_for("marketplace"))
        if product["farmer_id"] == session["user_id"]:
            flash("You cannot add your own product to the cart.", "error")
            return redirect(url_for("marketplace"))

        cart = get_cart()
        new_quantity = float(cart.get(str(product_id), 0)) + quantity
        if new_quantity > float(product["quantity"]):
            flash(f"Only {product['quantity']} units are currently available.", "error")
            return redirect(url_for("marketplace"))
        cart[str(product_id)] = new_quantity
        session["cart"] = cart
        session.modified = True
        flash("Product added to your cart.", "success")
        return redirect(url_for("cart"))
    finally:
        cursor.close()
        connection.close()


# SHOPPING CART: VIEW ITEMS
@app.route("/cart")
def cart():
    if not is_buyer():
        flash("Please log in as a buyer to view your cart.", "error")
        return redirect(url_for("login"))

    cart_data = get_cart()
    cart_items = []
    cart_total = 0.0
    if cart_data:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        try:
            ids = [int(pid) for pid in cart_data]
            placeholders = ",".join(["%s"] * len(ids))
            cursor.execute(
                f"""SELECT p.product_id, p.product_name, p.price, p.quantity,
                           p.unit, p.image, p.availability_status, p.farmer_id,
                           u.full_name AS farmer_name
                    FROM products p JOIN users u ON u.user_id = p.farmer_id
                    WHERE p.product_id IN ({placeholders})""",
                tuple(ids)
            )
            products = {str(row["product_id"]): row for row in cursor.fetchall()}
            cleaned_cart = {}
            for product_id, quantity in cart_data.items():
                product = products.get(product_id)
                if not product:
                    continue
                product["cart_quantity"] = quantity
                product["line_total"] = round(float(product["price"]) * quantity, 2)
                product["can_order"] = (
                    product["availability_status"] == "available"
                    and float(product["quantity"]) >= quantity
                    and float(product["quantity"]) > 0
                )
                cart_items.append(product)
                cleaned_cart[product_id] = quantity
                cart_total += product["line_total"]
            session["cart"] = cleaned_cart
        finally:
            cursor.close()
            connection.close()

    return render_template("cart.html", cart_items=cart_items, cart_total=round(cart_total, 2))


# SHOPPING CART: UPDATE QUANTITIES
@app.route("/cart/update", methods=["POST"])
def update_cart():
    if not is_buyer():
        return redirect(url_for("login"))
    cart_data = get_cart()
    updated = {}
    for product_id in cart_data:
        raw = request.form.get(f"quantity_{product_id}", cart_data[product_id])
        try:
            quantity = float(raw)
            if quantity > 0:
                updated[product_id] = quantity
        except (TypeError, ValueError):
            continue
    session["cart"] = updated
    session.modified = True
    flash("Cart quantities updated. Stock will be checked again at checkout.", "success")
    return redirect(url_for("cart"))


# SHOPPING CART: REMOVE ITEM
@app.route("/cart/remove/<int:product_id>", methods=["POST"])
def remove_from_cart(product_id):
    if not is_buyer():
        return redirect(url_for("login"))
    cart_data = get_cart()
    cart_data.pop(str(product_id), None)
    session["cart"] = cart_data
    session.modified = True
    flash("Product removed from your cart.", "success")
    return redirect(url_for("cart"))


# SHOPPING CART: CHECKOUT (ONE ORDER PER FARMER)
@app.route("/checkout", methods=["POST"])
def checkout():
    if not is_buyer():
        flash("Please log in as a buyer to checkout.", "error")
        return redirect(url_for("login"))

    cart_data = get_cart()
    if not cart_data:
        flash("Your cart is empty.", "error")
        return redirect(url_for("cart"))

    delivery_address = request.form.get("delivery_address", "").strip()
    buyer_phone = request.form.get("buyer_phone", "").strip()
    fulfillment_method = request.form.get("fulfillment_method", "delivery").strip().lower()
    if fulfillment_method not in ["delivery", "pickup"]:
        flash("Choose a valid delivery or pickup method.", "error")
        return redirect(url_for("cart"))
    if fulfillment_method == "delivery" and not delivery_address:
        flash("Please enter a delivery address.", "error")
        return redirect(url_for("cart"))
    if not buyer_phone:
        flash("Please enter a contact phone number.", "error")
        return redirect(url_for("cart"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        connection.start_transaction()
        cursor = connection.cursor(dictionary=True)
        product_ids = sorted(int(pid) for pid in cart_data)
        placeholders = ",".join(["%s"] * len(product_ids))
        cursor.execute(
            f"""SELECT product_id, farmer_id, product_name, price, quantity, availability_status
                FROM products WHERE product_id IN ({placeholders})
                ORDER BY product_id FOR UPDATE""",
            tuple(product_ids)
        )
        products = {str(row["product_id"]): row for row in cursor.fetchall()}
        grouped = {}
        for product_id, quantity in cart_data.items():
            product = products.get(product_id)
            if not product:
                raise ValueError("A product in your cart no longer exists. Please review your cart.")
            if product["farmer_id"] == session["user_id"]:
                raise ValueError("You cannot order your own product.")
            if product["availability_status"] != "available" or float(product["quantity"]) <= 0:
                raise ValueError(f"{product['product_name']} is currently unavailable.")
            if quantity <= 0 or quantity > float(product["quantity"]):
                raise ValueError(f"Insufficient stock for {product['product_name']}. Available: {product['quantity']}.")
            grouped.setdefault(product["farmer_id"], []).append((product, quantity))

        created_order_ids = []
        for farmer_id, items in grouped.items():
            total = round(sum(float(product["price"]) * quantity for product, quantity in items), 2)
            cursor.execute(
                """INSERT INTO orders
                   (buyer_id, farmer_id, total_amount, order_status, delivery_address,
                    buyer_phone, fulfillment_method, delivery_status)
                   VALUES (%s, %s, %s, 'pending', %s, %s, %s, 'pending')""",
                (session["user_id"], farmer_id, total,
                 delivery_address or None, buyer_phone, fulfillment_method)
            )
            order_id = cursor.lastrowid
            created_order_ids.append(order_id)
            for product, quantity in items:
                cursor.execute(
                    """INSERT INTO order_items (order_id, product_id, quantity, unit_price)
                       VALUES (%s, %s, %s, %s)""",
                    (order_id, product["product_id"], quantity, product["price"])
                )
                cursor.execute(
                    """UPDATE products SET quantity = quantity - %s
                       WHERE product_id = %s AND quantity >= %s
                         AND availability_status = 'available'""",
                    (quantity, product["product_id"], quantity)
                )
                if cursor.rowcount != 1:
                    raise ValueError("Stock changed during checkout. Please review your cart and try again.")

        connection.commit()
        session["cart"] = {}
        session.modified = True
        order_list = ", ".join(f"#{order_id}" for order_id in created_order_ids)
        flash(f"Your order was placed successfully. Order number(s): {order_list}.", "success")
        return redirect(url_for("my_orders"))

    except ValueError as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(str(error), "error")
        return redirect(url_for("cart"))
    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not complete checkout: {error}", "error")
        return redirect(url_for("cart"))
    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# FARMER ORDER MANAGEMENT
@app.route("/farmer-orders")
def farmer_orders():
    if not is_farmer():
        flash("Please log in as a farmer to view orders.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                o.order_id,
                o.buyer_id,
                o.total_amount,
                o.order_status,
                o.order_date,
                o.delivery_address,
                o.fulfillment_method,
                o.delivery_status,
                o.buyer_phone AS order_buyer_phone,
                u.full_name AS buyer_name,
                u.email AS buyer_email,
                u.phone AS buyer_phone,
                oi.quantity AS ordered_quantity,
                oi.unit_price,
                p.product_name,
                p.unit
            FROM orders o
            JOIN users u ON o.buyer_id = u.user_id
            JOIN order_items oi ON o.order_id = oi.order_id
            JOIN products p ON oi.product_id = p.product_id
            WHERE o.farmer_id = %s
            ORDER BY o.order_date DESC, o.order_id DESC
            """,
            (session["user_id"],)
        )
        orders = cursor.fetchall()

        return render_template("farmer_orders.html", orders=orders)

    except mysql.connector.Error as error:
        flash(f"Could not load your orders: {error}", "error")
        return redirect(url_for("farmer_dashboard"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# FARMER ACCEPTS, REJECTS, OR COMPLETES AN ORDER
@app.route("/update-order-status/<int:order_id>", methods=["POST"])
def update_order_status(order_id):
    if not is_farmer():
        flash("Please log in as a farmer.", "error")
        return redirect(url_for("login"))

    new_status = request.form.get(
        "status",
        request.form.get("order_status", "")
    ).strip().lower()

    if new_status not in ["accepted", "rejected", "completed"]:
        flash("Invalid order status.", "error")
        return redirect(url_for("farmer_orders"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        connection.start_transaction()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT order_id, order_status
            FROM orders
            WHERE order_id = %s AND farmer_id = %s
            FOR UPDATE
            """,
            (order_id, session["user_id"])
        )
        order = cursor.fetchone()

        if not order:
            connection.rollback()
            flash("Order not found.", "error")
            return redirect(url_for("farmer_orders"))

        current_status = order["order_status"]

        if current_status == "pending" and new_status in ["accepted", "rejected"]:
            if new_status == "rejected":
                cursor.execute(
                    """
                    SELECT product_id, quantity
                    FROM order_items
                    WHERE order_id = %s
                    """,
                    (order_id,)
                )
                items = cursor.fetchall()

                for item in items:
                    cursor.execute(
                        """
                        UPDATE products
                        SET quantity = quantity + %s
                        WHERE product_id = %s
                        """,
                        (item["quantity"], item["product_id"])
                    )

        elif current_status == "accepted" and new_status == "completed":
            pass
        else:
            connection.rollback()
            flash(
                "Pending orders can be accepted or rejected. Only accepted orders can be marked completed.",
                "error"
            )
            return redirect(url_for("farmer_orders"))

        cursor.execute(
            """
            UPDATE orders
            SET order_status = %s
            WHERE order_id = %s AND farmer_id = %s
            """,
            (new_status, order_id, session["user_id"])
        )

        if cursor.rowcount != 1:
            connection.rollback()
            flash("The order status could not be updated. Please try again.", "error")
            return redirect(url_for("farmer_orders"))

        connection.commit()
        flash(f"Order #{order_id} marked as {new_status} successfully.", "success")
        return redirect(url_for("farmer_orders"))

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not update order status: {error}", "error")
        return redirect(url_for("farmer_orders"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# BUYER CANCELS A PENDING ORDER
@app.route("/cancel-order/<int:order_id>", methods=["POST"])
def cancel_order(order_id):
    if not is_buyer():
        flash("Please log in as a buyer to cancel an order.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        connection.start_transaction()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT order_id, order_status
            FROM orders
            WHERE order_id = %s AND buyer_id = %s
            FOR UPDATE
            """,
            (order_id, session["user_id"])
        )
        order = cursor.fetchone()

        if not order:
            connection.rollback()
            flash("Order not found.", "error")
            return redirect(url_for("my_orders"))

        if order["order_status"] != "pending":
            connection.rollback()
            flash("Only pending orders can be cancelled.", "error")
            return redirect(url_for("my_orders"))

        cursor.execute(
            """
            SELECT product_id, quantity
            FROM order_items
            WHERE order_id = %s
            """,
            (order_id,)
        )
        items = cursor.fetchall()

        for item in items:
            cursor.execute(
                """
                UPDATE products
                SET quantity = quantity + %s
                WHERE product_id = %s
                """,
                (item["quantity"], item["product_id"])
            )

        cursor.execute(
            """
            UPDATE orders
            SET order_status = 'cancelled'
            WHERE order_id = %s AND buyer_id = %s AND order_status = 'pending'
            """,
            (order_id, session["user_id"])
        )

        if cursor.rowcount != 1:
            connection.rollback()
            flash("The order could not be cancelled. Please refresh and try again.", "error")
            return redirect(url_for("my_orders"))

        connection.commit()
        flash(f"Order #{order_id} cancelled successfully. Product stock has been restored.", "success")
        return redirect(url_for("my_orders"))

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not cancel order: {error}", "error")
        return redirect(url_for("my_orders"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# BUYER PRODUCT REVIEW SUBMISSION
@app.route("/submit-review/<int:product_id>", methods=["POST"])
def submit_review(product_id):
    if not is_buyer():
        flash("Please log in as a buyer to submit a review.", "error")
        return redirect(url_for("login"))

    try:
        order_id = int(request.form.get("order_id", "0"))
        rating = int(request.form.get("rating", "0"))
    except (TypeError, ValueError):
        flash("Please select a valid order and rating.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    review_text = request.form.get("review_text", "").strip()

    if rating < 1 or rating > 5:
        flash("Please choose a rating between 1 and 5 stars.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    if len(review_text) > 2000:
        flash("Your review must be 2,000 characters or fewer.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT o.order_id
            FROM orders o
            JOIN order_items oi ON oi.order_id = o.order_id
            WHERE o.order_id = %s
              AND o.buyer_id = %s
              AND oi.product_id = %s
              AND o.order_status = 'completed'
            LIMIT 1
            """,
            (order_id, session["user_id"], product_id)
        )

        eligible_order = cursor.fetchone()

        if not eligible_order:
            flash("You can review this product only after your order is completed.", "error")
            return redirect(url_for("product_detail", product_id=product_id))

        cursor.execute(
            """
            INSERT INTO product_reviews
                (order_id, product_id, buyer_id, rating, review_text)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (order_id, product_id, session["user_id"], rating, review_text or None)
        )

        connection.commit()
        flash("Thank you! Your product review has been submitted.", "success")
        return redirect(url_for("product_detail", product_id=product_id))

    except mysql.connector.IntegrityError:
        if connection and connection.is_connected():
            connection.rollback()
        flash("You have already reviewed this product for that order.", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not submit your review: {error}", "error")
        return redirect(url_for("product_detail", product_id=product_id))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# BUYER MARKETPLACE WITH SEARCH AND FILTERS
@app.route("/marketplace")
def marketplace():
    if not is_buyer():
        flash("Please log in as a buyer.", "error")
        return redirect(url_for("login"))

    search_query = request.args.get("search", "").strip()
    selected_category = request.args.get("category", "").strip()
    selected_location = request.args.get("location", "").strip()

    connection = get_db_connection()
    cursor = connection.cursor(dictionary=True)

    query = """
        SELECT
            p.product_id,
            p.product_name,
            p.description,
            p.price,
            p.quantity,
            p.unit,
            p.location,
            p.image,
            p.availability_status,
            p.category_id,
            c.category_name
        FROM products p
        JOIN categories c ON p.category_id = c.category_id
        WHERE 1 = 1
    """
    parameters = []

    if search_query:
        query += " AND p.product_name LIKE %s"
        parameters.append(f"%{search_query}%")

    if selected_category:
        query += " AND p.category_id = %s"
        parameters.append(selected_category)

    if selected_location:
        query += " AND p.location LIKE %s"
        parameters.append(f"%{selected_location}%")

    query += " ORDER BY p.created_at DESC"

    cursor.execute(query, tuple(parameters))
    products = cursor.fetchall()

    cursor.execute(
        "SELECT category_id, category_name FROM categories ORDER BY category_name"
    )
    categories = cursor.fetchall()

    cursor.close()
    connection.close()

    return render_template(
        "marketplace.html",
        products=products,
        categories=categories,
        search_query=search_query,
        selected_category=selected_category,
        selected_location=selected_location
    )


# BUYER DASHBOARD
@app.route("/buyer-dashboard")
def buyer_dashboard():
    if not is_buyer():
        flash("Please log in as a buyer to view your dashboard.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_orders,
                COALESCE(SUM(CASE WHEN order_status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_orders,
                COALESCE(SUM(CASE WHEN order_status = 'accepted' THEN 1 ELSE 0 END), 0) AS accepted_orders,
                COALESCE(SUM(CASE WHEN order_status = 'rejected' THEN 1 ELSE 0 END), 0) AS rejected_orders,
                COALESCE(SUM(CASE WHEN order_status = 'completed' THEN 1 ELSE 0 END), 0) AS completed_orders,
                COALESCE(SUM(CASE WHEN order_status = 'cancelled' THEN 1 ELSE 0 END), 0) AS cancelled_orders
            FROM orders
            WHERE buyer_id = %s
            """,
            (session["user_id"],)
        )
        stats = cursor.fetchone()

        return render_template(
            "buyer_dashboard.html",
            user_name=session.get("full_name", "Buyer"),
            total_orders=stats["total_orders"],
            pending_orders=stats["pending_orders"],
            accepted_orders=stats["accepted_orders"],
            rejected_orders=stats["rejected_orders"],
            completed_orders=stats["completed_orders"],
            cancelled_orders=stats["cancelled_orders"]
        )

    except mysql.connector.Error as error:
        flash(f"Could not load buyer dashboard: {error}", "error")
        return redirect(url_for("marketplace"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# BUYER ORDER HISTORY / TRACKING
@app.route("/my-orders")
def my_orders():
    if not is_buyer():
        flash("Please log in as a buyer to view your orders.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None
    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            """
            SELECT
                o.order_id,
                o.total_amount,
                o.order_status,
                o.order_date,
                o.delivery_address,
                o.buyer_phone,
                o.fulfillment_method,
                o.delivery_status,
                oi.quantity AS ordered_quantity,
                oi.unit_price,
                p.product_name,
                p.unit,
                u.full_name AS farmer_name
            FROM orders o
            JOIN order_items oi ON o.order_id = oi.order_id
            JOIN products p ON oi.product_id = p.product_id
            JOIN users u ON o.farmer_id = u.user_id
            WHERE o.buyer_id = %s
            ORDER BY o.order_date DESC, o.order_id DESC
            """,
            (session["user_id"],)
        )
        orders = cursor.fetchall()

        return render_template("my_orders.html", orders=orders)

    except mysql.connector.Error as error:
        flash(f"Could not load your orders: {error}", "error")
        return redirect(url_for("marketplace"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# BUYER ORDER REPORT
@app.route("/buyer-order-report")
def buyer_order_report():
    if not is_buyer():
        flash("Please log in as a buyer to view your order report.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        buyer_id = session["user_id"]

        cursor.execute(
            """
            SELECT
                COUNT(*) AS total_orders,
                COALESCE(SUM(CASE WHEN order_status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_orders,
                COALESCE(SUM(CASE WHEN order_status = 'accepted' THEN 1 ELSE 0 END), 0) AS accepted_orders,
                COALESCE(SUM(CASE WHEN order_status = 'rejected' THEN 1 ELSE 0 END), 0) AS rejected_orders,
                COALESCE(SUM(CASE WHEN order_status = 'completed' THEN 1 ELSE 0 END), 0) AS completed_orders,
                COALESCE(SUM(CASE WHEN order_status = 'cancelled' THEN 1 ELSE 0 END), 0) AS cancelled_orders
            FROM orders
            WHERE buyer_id = %s
            """,
            (buyer_id,)
        )

        summary = cursor.fetchone()

        cursor.execute(
            """
            SELECT
                o.order_id,
                p.product_name,
                u.full_name AS farmer_name,
                oi.quantity,
                oi.unit_price,
                o.total_amount,
                o.order_date,
                o.order_status AS status,
                o.delivery_address,
                o.buyer_phone,
                o.fulfillment_method,
                o.delivery_status
            FROM orders o
            JOIN order_items oi ON o.order_id = oi.order_id
            JOIN products p ON oi.product_id = p.product_id
            JOIN users u ON o.farmer_id = u.user_id
            WHERE o.buyer_id = %s
            ORDER BY o.order_date DESC, o.order_id DESC
            """,
            (buyer_id,)
        )

        orders = cursor.fetchall()

        return render_template(
            "buyer_order_list.html",
            total_orders=summary["total_orders"] or 0,
            pending_orders=summary["pending_orders"] or 0,
            accepted_orders=summary["accepted_orders"] or 0,
            rejected_orders=summary["rejected_orders"] or 0,
            completed_orders=summary["completed_orders"] or 0,
            cancelled_orders=summary["cancelled_orders"] or 0,
            orders=orders
        )

    except mysql.connector.Error as error:
        flash(f"Could not load buyer order report: {error}", "error")
        return redirect(url_for("my_orders"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# USER PROFILE MANAGEMENT
@app.route("/profile", methods=["GET", "POST"])
def profile():
    if "user_id" not in session:
        flash("Please log in to manage your profile.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)
        user_id = session["user_id"]
        farmer_profile_enabled = is_farmer()
        buyer_profile_enabled = is_buyer()

        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            phone = request.form.get("phone", "").strip()

            if not full_name:
                flash("Full name is required.", "error")
                return redirect(url_for("profile"))

            if len(full_name) > 100 or len(phone) > 20:
                flash("Please check the length of your name or phone number.", "error")
                return redirect(url_for("profile"))

            cursor.execute(
                "UPDATE users SET full_name = %s, phone = %s WHERE user_id = %s",
                (full_name, phone or None, user_id)
            )

            if farmer_profile_enabled:
                farm_name = request.form.get("farm_name", "").strip()
                farm_location = request.form.get("farm_location", "").strip()

                if len(farm_name) > 150 or len(farm_location) > 255:
                    connection.rollback()
                    flash("Please check the length of your farm details.", "error")
                    return redirect(url_for("profile"))

                cursor.execute(
                    """
                    UPDATE farmer_profiles
                    SET farm_name = %s, location = %s
                    WHERE user_id = %s
                    """,
                    (farm_name or None, farm_location or None, user_id)
                )

            if buyer_profile_enabled:
                buyer_address = request.form.get("address", "").strip()
                buyer_city = request.form.get("city", "").strip()

                if len(buyer_address) > 500 or len(buyer_city) > 100:
                    connection.rollback()
                    flash("Please check the length of your buyer address or city.", "error")
                    return redirect(url_for("profile"))

                cursor.execute(
                    """
                    UPDATE buyer_profiles
                    SET address = %s, city = %s
                    WHERE user_id = %s
                    """,
                    (buyer_address or None, buyer_city or None, user_id)
                )

            connection.commit()
            session["full_name"] = full_name
            flash("Your profile has been updated successfully.", "success")
            return redirect(url_for("profile"))

        cursor.execute(
            """
            SELECT full_name, email, phone
            FROM users
            WHERE user_id = %s
            """,
            (user_id,)
        )
        profile_data = cursor.fetchone()

        if not profile_data:
            session.clear()
            flash("Your account could not be found. Please log in again.", "error")
            return redirect(url_for("login"))

        if farmer_profile_enabled:
            cursor.execute(
                """
                SELECT farm_name, location AS farm_location
                FROM farmer_profiles
                WHERE user_id = %s
                """,
                (user_id,)
            )
            farmer_data = cursor.fetchone()
            if farmer_data:
                profile_data.update(farmer_data)

        if buyer_profile_enabled:
            cursor.execute(
                """
                SELECT address, city
                FROM buyer_profiles
                WHERE user_id = %s
                """,
                (user_id,)
            )
            buyer_data = cursor.fetchone()
            if buyer_data:
                profile_data.update(buyer_data)

        return render_template(
            "profile.html",
            profile=profile_data,
            is_farmer_profile=farmer_profile_enabled,
            is_buyer_profile=buyer_profile_enabled
        )

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not load or update your profile: {error}", "error")
        return redirect(url_for("home"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# MESSAGES INBOX
@app.route("/inbox")
def inbox():
    if "user_id" not in session:
        flash("Please log in to view your messages.", "error")
        return redirect(url_for("login"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        current_user_id = session["user_id"]

        cursor.execute(
            """
            SELECT
                u.user_id AS other_user_id,
                u.full_name AS other_user_name,
                m.message_text AS last_message,
                m.sent_at AS last_message_time,
                m.sender_id,
                (
                    SELECT COUNT(*)
                    FROM messages unread
                    WHERE unread.sender_id = u.user_id
                      AND unread.receiver_id = %s
                      AND unread.is_read = FALSE
                ) AS unread_count
            FROM messages m
            JOIN (
                SELECT
                    CASE
                        WHEN sender_id = %s THEN receiver_id
                        ELSE sender_id
                    END AS other_user_id,
                    MAX(message_id) AS latest_message_id
                FROM messages
                WHERE sender_id = %s OR receiver_id = %s
                GROUP BY
                    CASE
                        WHEN sender_id = %s THEN receiver_id
                        ELSE sender_id
                    END
            ) latest
                ON m.message_id = latest.latest_message_id
            JOIN users u
                ON u.user_id = latest.other_user_id
            ORDER BY m.sent_at DESC
            """,
            (
                current_user_id,
                current_user_id,
                current_user_id,
                current_user_id,
                current_user_id
            )
        )

        conversations = cursor.fetchall()

        return render_template(
            "inbox.html",
            conversations=conversations
        )

    except mysql.connector.Error as error:
        flash(f"Could not load your inbox: {error}", "error")
        return redirect(url_for("home"))

    finally:
        if cursor:
            cursor.close()

        if connection and connection.is_connected():
            connection.close()


# BUYER-FARMER MESSAGING
@app.route("/messages/<int:other_user_id>", methods=["GET"])
def messages(other_user_id):
    if "user_id" not in session:
        flash("Please log in to view messages.", "error")
        return redirect(url_for("login"))

    current_user_id = session["user_id"]

    if other_user_id == current_user_id:
        flash("You cannot start a conversation with yourself.", "error")
        return redirect(url_for("home"))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            "SELECT user_id, full_name, role FROM users WHERE user_id = %s",
            (other_user_id,)
        )
        other_user = cursor.fetchone()

        if not other_user:
            flash("The selected user was not found.", "error")
            return redirect(url_for("home"))

        current_role = session.get("role")
        other_role = other_user["role"]

        current_can_buyer = current_role in ["buyer", "both"]
        current_can_farmer = current_role in ["farmer", "both"]
        other_can_buyer = other_role in ["buyer", "both"]
        other_can_farmer = other_role in ["farmer", "both"]

        valid_pair = (
            (current_can_buyer and other_can_farmer)
            or (current_can_farmer and other_can_buyer)
        )

        if not valid_pair:
            flash("Messaging is available between buyers and farmers.", "error")
            return redirect(url_for("home"))

        product_id = request.args.get("product_id", type=int)

        if product_id:
            cursor.execute(
                "SELECT product_id, farmer_id FROM products WHERE product_id = %s",
                (product_id,)
            )
            product = cursor.fetchone()

            if not product or product["farmer_id"] != (
                other_user_id if current_can_buyer else current_user_id
            ):
                flash("This product is not associated with this conversation.", "error")
                return redirect(url_for("home"))

        cursor.execute(
            """
            SELECT message_id, sender_id, receiver_id, product_id,
                   message_text, sent_at
            FROM messages
            WHERE (sender_id = %s AND receiver_id = %s)
               OR (sender_id = %s AND receiver_id = %s)
            ORDER BY sent_at ASC, message_id ASC
            """,
            (current_user_id, other_user_id, other_user_id, current_user_id)
        )
        conversation = cursor.fetchall()

        cursor.execute(
            """
            UPDATE messages
            SET is_read = TRUE
            WHERE sender_id = %s
              AND receiver_id = %s
              AND is_read = FALSE
            """,
            (other_user_id, current_user_id)
        )

        connection.commit()

        return render_template(
            "messages.html",
            conversation=conversation,
            receiver_id=other_user_id,
            product_id=product_id,
            other_user=other_user
        )

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not load messages: {error}", "error")
        return redirect(url_for("home"))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


@app.route("/send-message", methods=["POST"])
def send_message():
    if "user_id" not in session:
        flash("Please log in to send a message.", "error")
        return redirect(url_for("login"))

    try:
        receiver_id = int(request.form.get("receiver_id", "0"))
    except (TypeError, ValueError):
        flash("Invalid message recipient.", "error")
        return redirect(url_for("home"))

    message_text = request.form.get("message_text", "").strip()
    product_value = request.form.get("product_id", "").strip()
    product_id = None

    if product_value:
        try:
            product_id = int(product_value)
        except ValueError:
            flash("Invalid product reference.", "error")
            return redirect(url_for("messages", other_user_id=receiver_id))

    if (
        receiver_id == session["user_id"]
        or not message_text
        or len(message_text) > 2000
    ):
        flash("Enter a message of 1 to 2,000 characters and a valid recipient.", "error")
        return redirect(url_for("messages", other_user_id=receiver_id))

    connection = None
    cursor = None

    try:
        connection = get_db_connection()
        cursor = connection.cursor(dictionary=True)

        cursor.execute(
            "SELECT user_id, role FROM users WHERE user_id = %s",
            (receiver_id,)
        )
        recipient = cursor.fetchone()

        if not recipient:
            flash("The message recipient was not found.", "error")
            return redirect(url_for("home"))

        sender_role = session.get("role")
        receiver_role = recipient["role"]

        sender_can_buyer = sender_role in ["buyer", "both"]
        sender_can_farmer = sender_role in ["farmer", "both"]
        receiver_can_buyer = receiver_role in ["buyer", "both"]
        receiver_can_farmer = receiver_role in ["farmer", "both"]

        valid_pair = (
            (sender_can_buyer and receiver_can_farmer)
            or (sender_can_farmer and receiver_can_buyer)
        )

        if not valid_pair:
            flash("Messages can only be sent between buyers and farmers.", "error")
            return redirect(url_for("home"))

        if product_id:
            cursor.execute(
                "SELECT farmer_id FROM products WHERE product_id = %s",
                (product_id,)
            )
            product = cursor.fetchone()

            expected_farmer_id = (
                receiver_id if sender_can_buyer else session["user_id"]
            )

            if not product or product["farmer_id"] != expected_farmer_id:
                flash("The selected product is not valid for this conversation.", "error")
                return redirect(url_for("messages", other_user_id=receiver_id))

        cursor.execute(
            """
            INSERT INTO messages
                (sender_id, receiver_id, product_id, message_text)
            VALUES (%s, %s, %s, %s)
            """,
            (session["user_id"], receiver_id, product_id, message_text)
        )

        connection.commit()
        flash("Message sent successfully.", "success")

        return redirect(
            url_for(
                "messages",
                other_user_id=receiver_id,
                product_id=product_id
            )
        )

    except mysql.connector.Error as error:
        if connection and connection.is_connected():
            connection.rollback()
        flash(f"Could not send message: {error}", "error")
        return redirect(url_for("messages", other_user_id=receiver_id))

    finally:
        if cursor:
            cursor.close()
        if connection and connection.is_connected():
            connection.close()


# HANDLE LARGE IMAGE UPLOADS
@app.errorhandler(413)
def file_too_large(error):
    flash("Image is too large. Please upload an image under 5 MB.", "error")
    return redirect(url_for("add_product"))


# LOGOUT
@app.route("/logout")
def logout():
    session.clear()
    flash("You have logged out successfully.", "success")
    return redirect(url_for("home"))


if __name__ == "__main__":
    app.run(debug=True)
