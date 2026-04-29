import os
import json
import sqlite3
import boto3
from datetime import datetime
from dotenv import load_dotenv
from flask import Flask, render_template, request
from werkzeug.utils import secure_filename

load_dotenv()

app = Flask(__name__)

UPLOAD_FOLDER = "static/uploads"
DATA_FOLDER = "data"
DB_PATH = os.path.join(DATA_FOLDER, "fastretail.db")

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER

AWS_REGION = os.getenv("AWS_REGION")
S3_BUCKET_NAME = os.getenv("S3_BUCKET_NAME")

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(DATA_FOLDER, exist_ok=True)

s3_client = boto3.client(
    "s3",
    region_name=AWS_REGION,
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    aws_session_token=os.getenv("AWS_SESSION_TOKEN")
)

rekognition_client = boto3.client(
    "rekognition",
    region_name=AWS_REGION,
    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY"),
    aws_session_token=os.getenv("AWS_SESSION_TOKEN")
)


def crear_base_datos():
    conexion = sqlite3.connect(DB_PATH)
    cursor = conexion.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS productos_clasificados (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nombre_imagen TEXT NOT NULL,
            bucket_s3 TEXT NOT NULL,
            ruta_s3 TEXT NOT NULL,
            categoria_asignada TEXT NOT NULL,
            etiquetas_detectadas TEXT NOT NULL,
            confianza_maxima REAL NOT NULL,
            fecha_procesado TEXT NOT NULL
        )
    """)

    conexion.commit()
    conexion.close()


def asignar_categoria(etiquetas):
    categorias = {
        "Ropa": [
            "Clothing", "Apparel", "Shirt", "T-Shirt", "Pants", "Jeans",
            "Dress", "Skirt", "Jacket", "Coat", "Sweater"
        ],
        "Calzado": [
            "Shoe", "Footwear", "Sneaker", "Boot", "Sandal"
        ],
        "Bolsos": [
            "Bag", "Handbag", "Backpack", "Purse"
        ],
        "Accesorios": [
            "Watch", "Jewelry", "Accessory", "Glasses", "Sunglasses",
            "Hat", "Cap", "Belt"
        ]
    }

    nombres_etiquetas = [etiqueta["Name"] for etiqueta in etiquetas]

    for categoria, palabras_clave in categorias.items():
        for nombre in nombres_etiquetas:
            if nombre in palabras_clave:
                return categoria

    return "Otros / Revisión manual"


def guardar_resultado(nombre_imagen, bucket_s3, ruta_s3, categoria, etiquetas):
    confianza_maxima = max([e["Confidence"] for e in etiquetas]) if etiquetas else 0

    etiquetas_json = json.dumps(
        [
            {
                "nombre": e["Name"],
                "confianza": round(e["Confidence"], 2)
            }
            for e in etiquetas
        ],
        ensure_ascii=False
    )

    conexion = sqlite3.connect(DB_PATH)
    cursor = conexion.cursor()

    cursor.execute("""
        INSERT INTO productos_clasificados (
            nombre_imagen,
            bucket_s3,
            ruta_s3,
            categoria_asignada,
            etiquetas_detectadas,
            confianza_maxima,
            fecha_procesado
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (
        nombre_imagen,
        bucket_s3,
        ruta_s3,
        categoria,
        etiquetas_json,
        confianza_maxima,
        datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ))

    conexion.commit()
    id_registro = cursor.lastrowid
    conexion.close()

    return id_registro


def obtener_historial():
    conexion = sqlite3.connect(DB_PATH)
    conexion.row_factory = sqlite3.Row
    cursor = conexion.cursor()

    cursor.execute("""
        SELECT
            id,
            nombre_imagen,
            bucket_s3,
            ruta_s3,
            categoria_asignada,
            etiquetas_detectadas,
            confianza_maxima,
            fecha_procesado
        FROM productos_clasificados
        ORDER BY id DESC
    """)

    registros = []

    for fila in cursor.fetchall():
        etiquetas = json.loads(fila["etiquetas_detectadas"])

        etiquetas_texto = ", ".join(
            [f'{e["nombre"]} ({e["confianza"]}%)' for e in etiquetas]
        )

        registros.append({
            "id": fila["id"],
            "nombre_imagen": fila["nombre_imagen"],
            "bucket_s3": fila["bucket_s3"],
            "ruta_s3": fila["ruta_s3"],
            "categoria_asignada": fila["categoria_asignada"],
            "etiquetas_detectadas": etiquetas_texto,
            "confianza_maxima": round(fila["confianza_maxima"], 2),
            "fecha_procesado": fila["fecha_procesado"]
        })

    conexion.close()
    return registros


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/upload", methods=["POST"])
def upload():
    if "imagen" not in request.files:
        return "No se ha enviado ninguna imagen"

    imagen = request.files["imagen"]

    if imagen.filename == "":
        return "No se ha seleccionado ningún archivo"

    nombre_archivo = secure_filename(imagen.filename)

    ruta_local = os.path.join(app.config["UPLOAD_FOLDER"], nombre_archivo)
    imagen.save(ruta_local)

    ruta_web = "/" + ruta_local.replace("\\", "/")
    s3_key = f"imagenes/{nombre_archivo}"

    s3_client.upload_file(
        ruta_local,
        S3_BUCKET_NAME,
        s3_key
    )

    respuesta_rekognition = rekognition_client.detect_labels(
        Image={
            "S3Object": {
                "Bucket": S3_BUCKET_NAME,
                "Name": s3_key
            }
        },
        MaxLabels=10,
        MinConfidence=70
    )

    etiquetas = respuesta_rekognition["Labels"]
    categoria = asignar_categoria(etiquetas)

    id_registro = guardar_resultado(
        nombre_archivo,
        S3_BUCKET_NAME,
        s3_key,
        categoria,
        etiquetas
    )

    return render_template(
        "resultado.html",
        id_registro=id_registro,
        nombre_archivo=nombre_archivo,
        bucket_s3=S3_BUCKET_NAME,
        s3_key=s3_key,
        ruta_web=ruta_web,
        categoria=categoria,
        etiquetas=etiquetas
    )


@app.route("/historial")
def historial():
    registros = obtener_historial()
    return render_template("historial.html", registros=registros)


if __name__ == "__main__":
    crear_base_datos()
    app.run(debug=True)