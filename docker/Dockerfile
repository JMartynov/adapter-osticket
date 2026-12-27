# syntax=docker/dockerfile:1
# One image for every osTicket version (T-07). Values come from versions.toml through stand.py.
# osTicket's code is downloaded while building, checked by SHA-256 and never changed or committed.
ARG PHP_IMAGE
ARG MAILPIT_IMAGE

FROM ${MAILPIT_IMAGE} AS mailpit

FROM ${PHP_IMAGE}
ARG OSTICKET_VERSION
ARG OSTICKET_SHA256

# mysqli is the only extension osTicket requires. gd, intl, zip and imap are recommendations and
# would need Debian packages; they are left out on purpose (docker/README.md, "Limits").
RUN docker-php-ext-install -j2 mysqli gettext && a2enmod rewrite

COPY --from=mailpit /mailpit /usr/local/bin/mailpit
COPY php.ini "$PHP_INI_DIR/conf.d/saf-stand.ini"
COPY apache.conf /etc/apache2/conf-enabled/saf-stand.conf

# The verified archive stays in the image, outside the web folder: check_core.sh compares with it.
ADD --checksum=sha256:${OSTICKET_SHA256} \
    https://github.com/osTicket/osTicket/releases/download/v${OSTICKET_VERSION}/osTicket-v${OSTICKET_VERSION}.zip \
    /opt/osticket/osticket.zip
RUN echo "${OSTICKET_SHA256}  /opt/osticket/osticket.zip" > /opt/osticket/SHA256SUM
COPY extract.php check_core.sh install.sh /opt/osticket/
RUN sha256sum --check --quiet /opt/osticket/SHA256SUM \
    && php /opt/osticket/extract.php /opt/osticket/osticket.zip /tmp/osticket \
    && cp -a /tmp/osticket/upload/. /var/www/html/ \
    && rm -rf /tmp/osticket

# Looks for the form, not the status: 1.16.6 sends its login page with status 422.
HEALTHCHECK --interval=5s --timeout=5s --start-period=120s --retries=12 \
    CMD test ! -e /var/www/html/setup && curl -sS http://127.0.0.1/scp/login.php | grep -q 'name="passwd"'

ENTRYPOINT ["sh", "/opt/osticket/install.sh"]
CMD ["apache2-foreground"]
