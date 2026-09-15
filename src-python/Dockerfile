# Lambda container image for the owner-scoped backend.
#
# ffmpeg is required: speech metrics (pace, pauses, duration) and Azure
# pronunciation normalization both shell out to it. Without it those measured
# signals silently degrade to zero, so it is installed rather than assumed.
FROM public.ecr.aws/lambda/python:3.12

# Static ffmpeg build keeps the image small and avoids a full package tree.
ARG FFMPEG_RELEASE=https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz
RUN dnf install -y tar xz && \
    curl -fsSL "${FFMPEG_RELEASE}" -o /tmp/ffmpeg.tar.xz && \
    mkdir -p /tmp/ffmpeg && \
    tar -xJf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg --strip-components=1 && \
    install -m 0755 /tmp/ffmpeg/ffmpeg /usr/local/bin/ffmpeg && \
    install -m 0755 /tmp/ffmpeg/ffprobe /usr/local/bin/ffprobe && \
    rm -rf /tmp/ffmpeg /tmp/ffmpeg.tar.xz && \
    dnf clean all

# Dependencies are installed from the pinned project metadata so the deployed
# image matches what the test suite runs against.
COPY pyproject.toml ${LAMBDA_TASK_ROOT}/
RUN python -m pip install --no-cache-dir --upgrade pip && \
    python -m pip install --no-cache-dir "${LAMBDA_TASK_ROOT}" && \
    python -m pip uninstall -y english-coach-backend

COPY app ${LAMBDA_TASK_ROOT}/app
COPY main.py lambda_handler.py ${LAMBDA_TASK_ROOT}/

# Production posture: DynamoDB only. Startup validation refuses anything else.
ENV APP_ENVIRONMENT=production \
    PERSISTENCE_BACKEND=dynamodb \
    PYTHONDONTWRITEBYTECODE=1

CMD ["lambda_handler.handler"]
