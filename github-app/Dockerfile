FROM python:3.12-slim

WORKDIR /app

COPY github-app/requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY github-app/app.py .
COPY .github/scripts/job_admission.py .
COPY .github/scripts/review.py .
COPY .github/scripts/review_model_state.py .
COPY .github/scripts/review_context.py .
COPY .github/scripts/review_progress.py .
COPY .github/scripts/testcase.py .
COPY .github/scripts/testcase_context.py .
COPY .github/scripts/testcase_selection.py .

ENV PORT=8080
EXPOSE 8080

CMD ["sh", "-c", "uvicorn app:app --host 0.0.0.0 --port ${PORT:-8080}"]
