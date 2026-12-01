# Everything needed to run this, including the OCR engine, which is the part
# that makes "just pip install it" insufficient: Tesseract is a native binary,
# not a Python package.
FROM python:3.12-slim

# tesseract-ocr is the engine; -ita because the documents are Italian and the
# host machine this was developed on only had English, which the README lists
# as a limitation. In a container there is no reason to accept that.
RUN apt-get update && apt-get install -y --no-install-recommends \
        tesseract-ocr \
        tesseract-ocr-ita \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py ./
COPY *.json ./
COPY static/ ./static/

# Generate the corpus and its labels at BUILD time, so the image is useful the
# moment it starts rather than after someone reads the README and runs two
# scripts. describe_samples.py runs the full pipeline over all 17 documents,
# which also means the build fails if the pipeline is broken.
RUN python make_samples.py && python describe_samples.py

# No idle shutdown in a container: whoever is running this wants it up until
# they stop the container, and a demo that quits itself after 20 minutes looks
# broken rather than considerate.
ENV IDLE_MINUTES=0

# The LLM structurer stays off. It is not reachable from the UI anyway, but an
# image that could spend somebody's money if ALLOW_LLM were ever set in the
# environment is not something to hand out.
ENV ALLOW_LLM=""

EXPOSE 8077

# 0.0.0.0 inside the container, which is required for -p to reach it. What is
# actually exposed on the host is decided by the port mapping, not by this.
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8077"]
