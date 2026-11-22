import os
os.environ["OMP_NUM_THREADS"] = "1"
os.environ["MKL_NUM_THREADS"] = "1"

import io
import base64
import logging
import gc
import threading
import torch
import torch.nn as nn
import timm
import cv2
import numpy as np
from PIL import Image
from torchvision import transforms
from fastapi import FastAPI, File, UploadFile, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="PneumoFusion API", version="2.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------
# EFFICIENTNET-B2 MODEL SETUP & GRAD-CAM
# ---------------------------------------------------------
device = torch.device("cpu")

MODEL_PATH = "best_model.pth"
DRIVE_FILE_ID = "1jn6n-yIH9_uF8n73SruMZx1Boffa-5qg"


def ensure_model():
    """Download best_model.pth from Google Drive if it is not present locally."""
    if os.path.exists(MODEL_PATH):
        logger.info("Model file found locally: %s", MODEL_PATH)
        return

    logger.info("Downloading model from Google Drive...")
    try:
        import gdown
        gdown.download(id=DRIVE_FILE_ID, output=str(MODEL_PATH), quiet=False)
        gc.collect()
    except Exception as exc:
        logger.error("Failed to download model: %s", exc)
        raise RuntimeError(f"Failed to download model: {exc}") from exc

    if not os.path.exists(MODEL_PATH):
        raise RuntimeError("Model file missing after download attempt")

    logger.info("Model downloaded successfully: %s", MODEL_PATH)


def load_model():
    with torch.no_grad():
        m = timm.create_model("efficientnet_b2", pretrained=False)
        num_features = m.classifier.in_features
        m.classifier = nn.Sequential(
            nn.Dropout(0.4),
            nn.Linear(num_features, 256),
            nn.ReLU(),
            nn.Dropout(0.2),
            nn.Linear(256, 2),
        )
        state_dict = torch.load(MODEL_PATH, map_location="cpu")
        m.load_state_dict(state_dict)
        m.eval()
        del state_dict
        gc.collect()
        return m


model_ready = False
model_lock = threading.Lock()
model_container = {}


def model_initializer():
    """Initialize model in a background thread and set model_ready flag."""
    global model_ready
    try:
        ensure_model()
        loaded = load_model()
        with model_lock:
            model_container["model"] = loaded
            model_ready = True
    except Exception as exc:
        logger.error("Model initialization failed: %s", exc)
        with model_lock:
            model_ready = False


def get_model():
    """Return initialized model safely or raise HTTPException if not ready."""
    with model_lock:
        m = model_container.get("model")
    if not model_ready or m is None:
        raise HTTPException(status_code=503, detail="Model not ready yet")
    return m


def start_model_thread():
    """Start model initialization in background so Uvicorn binds port immediately."""
    t = threading.Thread(target=model_initializer, daemon=True)
    t.start()


start_model_thread()


@app.get("/")
async def health_check():
    """Simple health check endpoint."""
    return {"status": "ok", "model_ready": model_ready}


transform = transforms.Compose([
    transforms.Resize((224, 224)),
    transforms.ToTensor(),
    transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
])


def generate_gradcam(m, img_pil, tensor, target_class):
    activations = []
    gradients = []
    target_layer = m.conv_head

    def forward_hook(module, inp, out):
        activations.append(out)

    def backward_hook(module, grad_in, grad_out):
        gradients.append(grad_out[0])

    fh = target_layer.register_forward_hook(forward_hook)
    bh = target_layer.register_full_backward_hook(backward_hook)

    m.zero_grad()
    output = m(tensor)
    score = output[0, target_class]
    score.backward()

    fh.remove()
    bh.remove()

    grads = gradients[0].cpu().data.numpy()[0]
    acts = activations[0].cpu().data.numpy()[0]

    weights = np.mean(grads, axis=(1, 2))
    cam = np.zeros(acts.shape[1:], dtype=np.float32)
    for i, w in enumerate(weights):
        cam += w * acts[i]

    cam = np.maximum(cam, 0)
    if cam.max() > 0:
        cam = cam / cam.max()

    orig_np = np.array(img_pil.resize((224, 224)))
    cam_resized = cv2.resize(cam, (224, 224))

    heatmap = cv2.applyColorMap(np.uint8(255 * cam_resized), cv2.COLORMAP_JET)
    heatmap = cv2.cvtColor(heatmap, cv2.COLOR_BGR2RGB)
    heatmap_overlay = np.uint8(0.6 * orig_np + 0.4 * heatmap)

    circled_img = orig_np.copy()
    mask = (cam_resized > 0.65).astype(np.uint8) * 255
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    valid_contours = []
    for cnt in contours:
        area = cv2.contourArea(cnt)
        if area >= 150:
            valid_contours.append((cnt, area))

    valid_contours.sort(key=lambda x: x[1], reverse=True)

    drawn_count = 0
    for cnt, area in valid_contours:
        if drawn_count >= 2:
            break
        (x, y), radius = cv2.minEnclosingCircle(cnt)
        center = (int(x), int(y))
        radius = int(radius) + 10
        cv2.circle(circled_img, center, radius, (255, 60, 60), 3)
        drawn_count += 1

    def to_base64(arr):
        pil_out = Image.fromarray(arr)
        buf = io.BytesIO()
        pil_out.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("utf-8")

    return to_base64(heatmap_overlay), to_base64(circled_img)


# ---------------------------------------------------------
# API ENDPOINTS
# ---------------------------------------------------------

@app.post("/predict")
async def predict(file: UploadFile = File(...)):
    m = get_model()
    try:
        contents = await file.read()
        if not contents:
            raise HTTPException(status_code=400, detail="No file uploaded")
        img = Image.open(io.BytesIO(contents)).convert("RGB")
        tensor = transform(img).unsqueeze(0).to(device)

        with torch.no_grad():
            probs = torch.softmax(m(tensor), dim=1)[0]

        classes = ["NORMAL", "PNEUMONIA"]
        pred_idx = probs.argmax().item()
        prediction = classes[pred_idx]

        normal_prob = round(probs[0].item() * 100, 1)
        pneumonia_prob = round(probs[1].item() * 100, 1)
        confidence = round(probs[pred_idx].item() * 100, 1)

        heatmap_b64, circled_b64 = generate_gradcam(
            m, img, tensor.clone().detach().requires_grad_(True), pred_idx
        )

        return {
            "status": "success",
            "prediction": prediction,
            "confidence": confidence,
            "normal_prob": normal_prob,
            "pneumonia_prob": pneumonia_prob,
            "heatmap_image_base64": heatmap_b64,
            "circled_image_base64": circled_b64,
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error during /predict handling")
        raise HTTPException(status_code=500, detail=f"Prediction failed: {str(e)}")
