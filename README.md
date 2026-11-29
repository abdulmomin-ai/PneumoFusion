# PneumoFusion

An AI-assisted chest X-ray pneumonia screening platform and clinical Q&A assistant developed as an 8th-semester BS-CS thesis project. It pairs deep learning visual classification and explainability (**EfficientNet-B2** with **Grad-CAM**) with a **React 19** frontend, an **Express.js** backend backed by **MongoDB**, and an **n8n** retrieval-augmented medical assistant.

## Key Highlights

- **Explainable Chest X-Ray Screening**: Classifies chest X-rays (`NORMAL` vs. `PNEUMONIA`) using an **EfficientNet-B2** (`timm`) model (`best_model.pth`, `224x224` input) and generates **Grad-CAM** heatmaps and region overlays via OpenCV.
- **Grounded Clinical Assistant**: Connects `AssistantCard.jsx` in the React frontend through an Express proxy (`/api/pf-chat`) to an **n8n** workflow (`Simple Vector Store2` + `Embeddings Google Gemini2` + `Groq Chat Model` + `Simple Memory`) for concise, context-aware answers.
- **Clean Multi-Service Separation**: Organizes the UI (`client/`), REST API & proxy (`api/`), PyTorch/FastAPI inference (`ml-service/`), and exported workflow JSON (`n8n/`) into clear service boundaries.
- **Production-Minded Backend**: Includes `httpOnly` JWT cookie authentication, cached Mongoose connections (`lib/db.js`), optional fallback routing (`FASTAPI_URL_FALLBACK`), and environment-driven configuration.

## System Architecture & Data Flow

```text
[React 19 UI :8080]
   ├── /api/auth, /api/results ──▶ [Express API :5000] ──▶ [MongoDB (Mongoose)]
   │                                      │
   │                                      └── POST /predict ──▶ [FastAPI + PyTorch :8000]
   │                                                            (EfficientNet-B2 + Grad-CAM)
   └── AssistantCard.jsx ──────▶ POST /api/pf-chat ──▶ [n8n Webhook :5678]
                                                         (AI Agent + Groq + Memory + Gemini RAG)