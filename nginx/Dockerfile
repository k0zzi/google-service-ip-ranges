FROM nginx:1.31-alpine

# openssl: generates the CA and the server certificate on first start
RUN apk add --no-cache openssl tzdata && rm -f /etc/nginx/conf.d/default.conf

COPY default.conf /etc/nginx/conf.d/default.conf
COPY 40-setup.sh /docker-entrypoint.d/40-setup.sh
RUN chmod +x /docker-entrypoint.d/40-setup.sh

EXPOSE 443
