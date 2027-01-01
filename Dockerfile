FROM python:3.13-alpine
COPY xbt_compass.py /usr/local/bin/xbt_compass.py
CMD ["python3", "-u", "/usr/local/bin/xbt_compass.py"]
