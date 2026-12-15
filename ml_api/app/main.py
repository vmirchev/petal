"""FastAPI entry point for the ONNX flower-classifier deployment bundle."""

from __future__ import annotations

from contextlib import asynccontextmanager
from io import BytesIO
import os
from time import perf_counter

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field

from .inference import OnnxFlowerClassifier
from .settings import model_dir


class PredictionResponse(BaseModel):
    class_index: int
    class_name: str
    confidence: float = Field(ge=0, le=1)


class ModelResponse(BaseModel):
    architecture: str
    source_run_name: str | None = None


class PredictResponse(BaseModel):
    model: ModelResponse
    inference_time_ms: float = Field(ge=0)
    recognition_status: str
    energy_score: float | None = None
    energy_threshold: float | None = None
    predictions: list[PredictionResponse]


class SupportedClassesResponse(BaseModel):
    version_name: str
    classes: list[str]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.classifier = OnnxFlowerClassifier(model_dir())
    expected_run = os.environ.get("EXPECTED_MODEL_RUN_NAME")
    if expected_run is not None and (not expected_run or app.state.classifier.model_info["source_run_name"] != expected_run):
        raise ValueError("Loaded model run does not match EXPECTED_MODEL_RUN_NAME")
    yield


app = FastAPI(
    title="Cat-Safe Flower Classifier API",
    version="0.1.0",
    description="Image inference using a validated ONNX bundle.",
    lifespan=lifespan,
)


@app.get("/health")
def health(request: Request) -> dict[str, object]:
    classifier: OnnxFlowerClassifier = request.app.state.classifier
    return {"status": "ok", "classes": len(classifier.classes), "model_dir": str(classifier.bundle_dir),
            "model": classifier.model_info}


@app.get("/model/classes", response_model=SupportedClassesResponse, responses={204: {"description": "Class list unchanged"}})
def supported_classes(request: Request, version_name: str | None = None) -> SupportedClassesResponse | Response:
    classifier: OnnxFlowerClassifier = request.app.state.classifier
    if version_name == classifier.class_list_version:
        return Response(status_code=204)
    return SupportedClassesResponse(version_name=classifier.class_list_version, classes=classifier.classes)


@app.post("/predict", response_model=PredictResponse)
async def predict(request: Request, image: UploadFile = File(...)) -> PredictResponse:
    if image.content_type and not image.content_type.startswith("image/"):
        raise HTTPException(status_code=415, detail="Upload an image file.")
    data = await image.read()
    if not data:
        raise HTTPException(status_code=400, detail="The uploaded file is empty.")
    try:
        with Image.open(BytesIO(data)) as source:
            started_at = perf_counter()
            result = request.app.state.classifier.classify(source, top_k=3)
            inference_time_ms = (perf_counter() - started_at) * 1000
    except (UnidentifiedImageError, OSError) as error:
        raise HTTPException(status_code=400, detail="The uploaded file is not a readable image.") from error
    classifier: OnnxFlowerClassifier = request.app.state.classifier
    return PredictResponse(
        model=ModelResponse(**classifier.model_info),
        inference_time_ms=inference_time_ms,
        recognition_status=result.recognition_status,
        energy_score=result.energy_score,
        energy_threshold=result.energy_threshold,
        predictions=[PredictionResponse(**prediction.__dict__) for prediction in result.predictions],
    )
