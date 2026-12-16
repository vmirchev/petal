FROM php:8.4-cli-alpine3.23

WORKDIR /app
COPY *.php ./
COPY includes/ includes/
COPY assets/ assets/

CMD ["php", "-d", "upload_max_filesize=10M", "-d", "post_max_size=12M", "-S", "0.0.0.0:8090"]
