FROM python:3.13-alpine
COPY rental_price.py /usr/local/bin/rental_price.py
CMD ["python3", "-u", "/usr/local/bin/rental_price.py"]
