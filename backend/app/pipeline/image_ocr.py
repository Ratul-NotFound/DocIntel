"""Image and multi-page TIFF ingestion with OpenCV preprocessing and Tesseract OCR."""

import io
import logging
import subprocess
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageSequence, UnidentifiedImageError

from app.core.config import Settings, get_settings
from app.pipeline.errors import CorruptFileError, EmptyFileError, OCRTimeoutError, PipelineError
from app.pipeline.models import ParsedPage, StepEvent

logger = logging.getLogger(__name__)

DEFAULT_MAX_IMAGE_PIXELS = 89_478_485  # ~9459x9459 px Pillow safety limit
DEFAULT_MAX_TIFF_FRAMES = 500
_DESKEW_MIN_DEG = 0.3
_DESKEW_MAX_DEG = 15.0


@dataclass(frozen=True)
class OCRRecognition:
    """Normalized output from an OCR backend."""

    text: str
    confidence: float  # 0.0..1.0
    word_count: int


class OCRBackend(Protocol):
    """Injectable OCR engine interface for real Tesseract or deterministic tests."""

    def detect_orientation(self, image: np.ndarray, timeout_seconds: int) -> int:
        """Return clockwise rotation angle in degrees (0, 90, 180, 270) to make image upright."""

    def recognize(self, image: np.ndarray, timeout_seconds: int) -> OCRRecognition:
        """Run OCR on a preprocessed grayscale/binary image."""


class TesseractOCRBackend:
    """Default OCR backend backed by the local Tesseract binary via pytesseract."""

    def detect_orientation(self, image: np.ndarray, timeout_seconds: int) -> int:
        """Use Tesseract OSD to detect 90-degree orientation; degrade gracefully on sparse text."""
        try:
            osd = pytesseract.image_to_osd(
                image,
                output_type=pytesseract.Output.DICT,
                timeout=timeout_seconds,
            )
            rotate_deg = int(osd.get("rotate", 0))
            return rotate_deg if rotate_deg in {0, 90, 180, 270} else 0
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            raise OCRTimeoutError(
                f"Tesseract OSD timed out after {timeout_seconds}s.",
                details={"timeout_seconds": timeout_seconds},
            ) from exc
        except (pytesseract.TesseractError, pytesseract.TesseractNotFoundError, ValueError):
            # Sparse/blank images routinely raise TesseractError("Too few characters")
            return 0

    def recognize(self, image: np.ndarray, timeout_seconds: int) -> OCRRecognition:
        """Run pytesseract.image_to_data and return line-structured text and mean confidence."""
        try:
            data = pytesseract.image_to_data(
                image,
                output_type=pytesseract.Output.DICT,
                timeout=timeout_seconds,
            )
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            raise OCRTimeoutError(
                f"Tesseract OCR timed out after {timeout_seconds}s.",
                details={"timeout_seconds": timeout_seconds},
            ) from exc
        except pytesseract.TesseractNotFoundError as exc:
            raise PipelineError(
                "Tesseract OCR binary is not installed or not found on PATH.",
                code="OCR_ENGINE_UNAVAILABLE",
                status_code=503,
            ) from exc
        except pytesseract.TesseractError as exc:
            if "timeout" in str(exc).lower():
                raise OCRTimeoutError(
                    f"Tesseract OCR timed out after {timeout_seconds}s.",
                    details={"timeout_seconds": timeout_seconds},
                ) from exc
            raise CorruptFileError(f"Tesseract failed to process image: {exc}") from exc

        return _parse_tesseract_data(data)


def _parse_tesseract_data(data: dict[str, list[Any]]) -> OCRRecognition:
    """Reconstruct lines and compute normalized mean word confidence (0.0..1.0)."""
    texts = data.get("text", [])
    confs = data.get("conf", [])
    blocks = data.get("block_num", [])
    pars = data.get("par_num", [])
    lines = data.get("line_num", [])

    grouped_lines: dict[tuple[int, int, int], list[str]] = {}
    valid_confs: list[float] = []

    for idx, raw_word in enumerate(texts):
        word = str(raw_word).strip()
        if not word:
            continue
        key = (
            int(blocks[idx]) if idx < len(blocks) else 0,
            int(pars[idx]) if idx < len(pars) else 0,
            int(lines[idx]) if idx < len(lines) else idx,
        )
        grouped_lines.setdefault(key, []).append(word)

        if idx < len(confs):
            try:
                conf_val = float(confs[idx])
                if conf_val >= 0.0:
                    valid_confs.append(min(100.0, conf_val))
            except (TypeError, ValueError):
                pass

    rendered_lines = [" ".join(words) for words in grouped_lines.values() if words]
    full_text = "\n".join(rendered_lines)
    mean_conf = (sum(valid_confs) / len(valid_confs) / 100.0) if valid_confs else 0.0
    mean_conf = round(max(0.0, min(1.0, mean_conf)), 4)
    return OCRRecognition(text=full_text, confidence=mean_conf, word_count=len(valid_confs))


def _to_grayscale(image: np.ndarray) -> np.ndarray:
    """Convert RGB/RGBA/BGR or 2D array into single-channel uint8 grayscale."""
    if image.ndim == 2:
        return image.astype(np.uint8, copy=False)
    if image.ndim == 3 and image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_RGBA2GRAY)
    if image.ndim == 3 and image.shape[2] == 3:
        return cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
    raise CorruptFileError("Unsupported image channel layout for OCR.")


def _apply_osd_rotation(gray: np.ndarray, rotate_deg: int) -> np.ndarray:
    """Rotate image clockwise by 90/180/270 degrees as reported by Tesseract OSD."""
    if rotate_deg == 90:
        return cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
    if rotate_deg == 180:
        return cv2.rotate(gray, cv2.ROTATE_180)
    if rotate_deg == 270:
        return cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return gray


def estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate small document skew angle in degrees within [-45, 45]."""
    h, w = gray.shape[:2]
    if h < 16 or w < 16:
        return 0.0

    _, binary_inv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if int(np.count_nonzero(binary_inv)) < 25:
        return 0.0

    kernel_w = min(25, max(5, w // 20))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_w, 3))
    dilated = cv2.dilate(binary_inv, kernel, iterations=1)

    contours, _ = cv2.findContours(dilated, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles: list[float] = []
    for contour in contours:
        if cv2.contourArea(contour) < 80:
            continue
        rect = cv2.minAreaRect(contour)
        rect_w, rect_h = rect[1]
        if rect_w < 10 and rect_h < 10:
            continue
        raw_angle = float(rect[2])
        if rect_w < rect_h:
            skew = raw_angle + 90.0 if raw_angle < 0.0 else raw_angle - 90.0
        else:
            skew = raw_angle if raw_angle <= 45.0 else raw_angle - 90.0
        if skew > 45.0:
            skew -= 90.0
        elif skew < -45.0:
            skew += 90.0
        if abs(skew) <= _DESKEW_MAX_DEG:
            angles.append(skew)

    if not angles:
        return 0.0
    return float(np.median(angles))


def _deskew_image(gray: np.ndarray) -> tuple[np.ndarray, float]:
    """Correct small rotational skew when detected angle is above noise floor."""
    angle = estimate_skew_angle(gray)
    if abs(angle) < _DESKEW_MIN_DEG or abs(angle) > _DESKEW_MAX_DEG:
        return gray, 0.0

    h, w = gray.shape[:2]
    center = (w / 2.0, h / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle, 1.0)
    rotated = cv2.warpAffine(
        gray,
        matrix,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return rotated, round(angle, 2)


def preprocess_image_for_ocr(
    image: np.ndarray,
    *,
    ocr_backend: OCRBackend | None = None,
    timeout_seconds: int = 30,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Run grayscale -> OSD auto-rotate -> deskew -> denoise -> adaptive threshold."""
    backend = ocr_backend or TesseractOCRBackend()
    gray = _to_grayscale(image)

    osd_rotate_deg = backend.detect_orientation(gray, timeout_seconds)
    oriented = _apply_osd_rotation(gray, osd_rotate_deg)
    deskewed, deskew_angle_deg = _deskew_image(oriented)

    denoised = cv2.fastNlMeansDenoising(
        deskewed,
        None,
        h=10,
        templateWindowSize=7,
        searchWindowSize=21,
    )

    h, w = denoised.shape[:2]
    min_dim = min(h, w)
    if min_dim >= 3:
        block_size = min(31, max(3, (min_dim // 2) | 1))
        if block_size % 2 == 0:
            block_size = max(3, block_size - 1)
        thresholded = cv2.adaptiveThreshold(
            denoised,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            block_size,
            11,
        )
    else:
        thresholded = denoised

    meta = {
        "osd_rotate_deg": osd_rotate_deg,
        "deskew_angle_deg": deskew_angle_deg,
        "width": int(w),
        "height": int(h),
    }
    return thresholded, meta


def ocr_numpy_image(
    image: np.ndarray,
    *,
    page_no: int = 1,
    settings: Settings | None = None,
    ocr_backend: OCRBackend | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> ParsedPage:
    """Preprocess an in-memory image array and run OCR, returning a ParsedPage."""
    cfg = settings or get_settings()
    backend = ocr_backend or TesseractOCRBackend()
    started = time.perf_counter()

    preprocessed, prep_meta = preprocess_image_for_ocr(
        image,
        ocr_backend=backend,
        timeout_seconds=cfg.ocr_timeout_seconds,
    )
    recognition = backend.recognize(preprocessed, cfg.ocr_timeout_seconds)
    duration_ms = max(0, int((time.perf_counter() - started) * 1000))

    threshold_norm = cfg.ocr_low_quality_threshold / 100.0
    warnings_list: list[str] = []
    status: str = "ok"
    if recognition.confidence < threshold_norm:
        status = "low_quality"
        warnings_list.append(
            f"OCR confidence {recognition.confidence:.2f} is below threshold {threshold_norm:.2f}."
        )
    if not recognition.text.strip():
        warnings_list.append(f"No readable text detected on page {page_no}.")

    metadata: dict[str, Any] = {**prep_meta, "word_count": recognition.word_count}
    if extra_metadata:
        metadata.update(extra_metadata)

    return ParsedPage(
        page_no=page_no,
        method="ocr",
        text=recognition.text,
        confidence=recognition.confidence,
        status=status,  # type: ignore[arg-type]
        warnings=warnings_list,
        duration_ms=duration_ms,
        metadata=metadata,
    )


def _open_image_guarded(file_path: Path, max_image_pixels: int) -> Image.Image:
    """Open an image while enforcing Pillow decompression-bomb limits."""
    previous_limit = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_image_pixels
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            img = Image.open(file_path)
            if (img.width * img.height) > max_image_pixels:
                img.close()
                raise CorruptFileError(
                    "Image exceeds maximum allowed pixel count (decompression bomb guard).",
                    details={
                        "width": img.width,
                        "height": img.height,
                        "max_pixels": max_image_pixels,
                    },
                )
            return img
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise CorruptFileError(
            "Image exceeds maximum allowed pixel count (decompression bomb guard)."
        ) from exc
    except (UnidentifiedImageError, OSError, SyntaxError, EOFError, ValueError) as exc:
        raise CorruptFileError(f"Unable to decode image '{file_path.name}': {exc}") from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_limit


def process_image_file(
    file_path: str | Path,
    *,
    settings: Settings | None = None,
    ocr_backend: OCRBackend | None = None,
    max_image_pixels: int = DEFAULT_MAX_IMAGE_PIXELS,
    max_tiff_frames: int = DEFAULT_MAX_TIFF_FRAMES,
) -> tuple[list[ParsedPage], list[StepEvent]]:
    """Process a JPG, PNG, or multi-page TIFF file into per-frame ParsedPage items."""
    path = Path(file_path)
    cfg = settings or get_settings()
    backend = ocr_backend or TesseractOCRBackend()

    pages: list[ParsedPage] = []
    events: list[StepEvent] = []

    with _open_image_guarded(path, max_image_pixels=max_image_pixels) as img:
        try:
            for frame_idx, frame in enumerate(ImageSequence.Iterator(img), start=1):
                if frame_idx > max_tiff_frames:
                    raise CorruptFileError(
                        f"TIFF exceeds maximum frame limit ({max_tiff_frames}).",
                        details={"max_tiff_frames": max_tiff_frames},
                    )
                if (frame.width * frame.height) > max_image_pixels:
                    raise CorruptFileError(
                        "Image frame exceeds maximum allowed pixel count.",
                        details={"frame": frame_idx},
                    )
                rgb_frame = frame.convert("RGB")
                rgb_array = np.asarray(rgb_frame)
                parsed_page = ocr_numpy_image(
                    rgb_array,
                    page_no=frame_idx,
                    settings=cfg,
                    ocr_backend=backend,
                    extra_metadata={"image_format": img.format or path.suffix.lstrip(".").upper()},
                )
                pages.append(parsed_page)
                events.append(
                    StepEvent(
                        stage="image_ocr",
                        page_number=frame_idx,
                        duration_ms=parsed_page.duration_ms,
                        status=parsed_page.status,
                        details={
                            "method": "ocr",
                            "confidence": parsed_page.confidence,
                            **parsed_page.metadata,
                        },
                    )
                )
        except (CorruptFileError, OCRTimeoutError, PipelineError):
            raise
        except (UnidentifiedImageError, OSError, SyntaxError, EOFError, ValueError) as exc:
            raise CorruptFileError(f"Corrupted image frame in '{path.name}': {exc}") from exc

    if not pages:
        raise EmptyFileError(f"Image '{path.name}' contains no readable frames.")

    return pages, events


def render_image_frame_png(
    file_path: str | Path,
    page_no: int = 1,
    *,
    max_width: int = 1600,
    max_image_pixels: int = DEFAULT_MAX_IMAGE_PIXELS,
) -> bytes:
    """Render a 1-based image/TIFF frame to PNG bytes for API preview streaming."""
    if page_no < 1:
        raise ValueError("page_no must be >= 1.")

    path = Path(file_path)
    with _open_image_guarded(path, max_image_pixels=max_image_pixels) as img:
        for idx, frame in enumerate(ImageSequence.Iterator(img), start=1):
            if idx == page_no:
                rgb = frame.convert("RGB")
                if max_width > 0 and rgb.width > max_width:
                    ratio = max_width / float(rgb.width)
                    new_h = max(1, int(rgb.height * ratio))
                    rgb = rgb.resize((max_width, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                rgb.save(buf, format="PNG")
                return buf.getvalue()

    raise IndexError(f"Frame {page_no} out of range for image '{path.name}'.")
