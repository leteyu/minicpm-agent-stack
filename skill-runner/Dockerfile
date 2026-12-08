FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MPLCONFIGDIR=/tmp/mpl

# 中文字体（图表）+ 成绩分析技能的可选依赖；缺失时技能会自动降级，但装上体验最好
RUN apt-get update \
 && apt-get install -y --no-install-recommends fonts-wqy-zenhei \
 && rm -rf /var/lib/apt/lists/* \
 && pip install --no-cache-dir "python-docx>=1.1,<2" "matplotlib>=3.8,<4" "openpyxl>=3.1,<4"

RUN useradd -r -u 10001 -m app
COPY app.py /app/app.py
USER 10001
WORKDIR /app
EXPOSE 8000
HEALTHCHECK --interval=20s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=3).status==200 else 1)"
CMD ["python", "/app/app.py"]
