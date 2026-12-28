#!/bin/sh
# Sammelteil von linux-abfrage.py (seit Portal 2.16.0): läuft auf dem abgefragten Linux-Server,
# liest nur und ändert nichts. Braucht nur POSIX-sh und die Werkzeuge der Grundinstallation;
# Python ist auf dem Server nicht nötig.
#
# Unterstützt: Debian und Abkömmlinge (dpkg) sowie die Red-Hat-Familie (RHEL, Rocky, AlmaLinux,
# CentOS Stream, Oracle Linux; rpm). Ausgabe: eine Zeile je Angabe, Felder durch Tabulator
# getrennt, erstes Feld die Art. linux-abfrage.py baut daraus die Meldung (docs/systeme.md).
# Tabulatoren und Zeilenumbrüche in Werten werden zu Leerzeichen.
#
# Ohne root ist fast alles lesbar. Was fehlt, steht in Zeilen "missing".

LC_ALL=C
export LC_ALL
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH

emit() {
    kind=$1
    shift
    printf '%s' "$kind"
    for field in "$@"; do
        printf '\t%s' "$(printf '%s' "$field" | tr '\t\r\n' '   ')"
    done
    printf '\n'
}

have() { command -v "$1" >/dev/null 2>&1; }

emit version 1

# --- Betriebssystem ------------------------------------------------------------------------
if [ -r /etc/os-release ]; then
    # In einer Unterschale, damit die Variablen der Datei nichts überschreiben.
    (
        . /etc/os-release
        emit os id "${ID:-}"
        emit os id_like "${ID_LIKE:-}"
        emit os name "${PRETTY_NAME:-${NAME:-}}"
        emit os version_id "${VERSION_ID:-}"
        emit os codename "${VERSION_CODENAME:-}"
    )
else
    emit missing "Betriebssystem"
fi
emit os kernel "$(uname -r)"
# Ohne das Paket hostname (z. B. Red Hat UBI) bleibt der Name des Kernels.
fqdn=$(hostname -f 2>/dev/null) || fqdn=""
[ -n "$fqdn" ] || fqdn=$(hostname 2>/dev/null) || fqdn=""
[ -n "$fqdn" ] || fqdn=$(cat /proc/sys/kernel/hostname 2>/dev/null) || fqdn=""
emit host fqdn "$fqdn"
emit host short "${fqdn%%.*}"
emit host now "$(date -u +%s)"
if [ -r /proc/uptime ]; then
    emit os uptime "$(cut -d' ' -f1 /proc/uptime)"
fi

# Neustart ausstehend: Debian legt die Datei an. Die Red-Hat-Familie fragt needs-restarting
# (dnf-utils, Exit 1 = Neustart nötig, 0 = nicht nötig); fehlt es (Minimalinstallation), gilt
# dieselbe Regel von Hand: ein Kernpaket ist nach dem letzten Start installiert worden.
if [ -e /var/run/reboot-required ] || [ -e /run/reboot-required ]; then
    emit os reboot yes
elif have dpkg-query; then
    emit os reboot no
elif have needs-restarting; then
    needs-restarting -r >/dev/null 2>&1
    case $? in
        0) emit os reboot no ;;
        1) emit os reboot yes ;;
        *) emit missing "Neustart ausstehend" ;;
    esac
elif have rpm && [ -r /proc/uptime ]; then
    boot=$(( $(date -u +%s) - $(cut -d. -f1 /proc/uptime) ))
    newest=$(rpm -q --qf '%{INSTALLTIME}\n' kernel kernel-core kernel-rt glibc linux-firmware \
        systemd udev openssl-libs gnutls dbus dbus-broker 2>/dev/null | grep -E '^[0-9]+$' | sort -n | tail -n 1)
    if [ -n "$newest" ] && [ "$newest" -gt "$boot" ]; then
        emit os reboot yes
    else
        emit os reboot no
    fi
else
    emit missing "Neustart ausstehend"
fi

# --- Hardware ------------------------------------------------------------------------------
if [ -r /proc/cpuinfo ]; then
    emit hw cpu "$(grep -m1 -E '^(model name|Model|cpu model)[[:space:]]*:' /proc/cpuinfo | cut -d: -f2-)"
    emit hw logical "$(grep -c '^processor' /proc/cpuinfo)"
fi
if have lscpu; then
    emit hw cores "$(lscpu -p=CORE,SOCKET 2>/dev/null | grep -v '^#' | sort -u | wc -l)"
fi
if [ -r /proc/meminfo ]; then
    emit hw memory_kb "$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)"
fi

# --- Auslastung (seit Portal 3.60.0) -------------------------------------------------------
# Zähler seit dem Start: Leerlauf (idle + iowait) und die Summe aller Zeiten, beide über alle
# Prozessoren. Das Portal rechnet aus zwei Läufen den Mittelwert dazwischen. printf statt print,
# damit awk große Zahlen nicht in Exponentialschreibweise ausgibt.
if [ -r /proc/stat ]; then
    cpu_counters=$(awk '/^cpu / {printf "%.0f %.0f", $5 + $6, $2 + $3 + $4 + $5 + $6 + $7 + $8 + $9; exit}' /proc/stat)
    emit load cpu_idle "${cpu_counters% *}"
    emit load cpu_total "${cpu_counters#* }"
else
    emit missing "CPU-Auslastung"
fi
if [ -r /proc/meminfo ]; then
    emit load memory_available_kb "$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)"
fi

# --- Adressen ------------------------------------------------------------------------------
# Global gültige Adressen ohne kurzlebige IPv6-Adressen (Privacy Extensions) und ohne die
# Brücken von Containern und virtuellen Maschinen.
if have ip; then
    ip -o addr show scope global 2>/dev/null | while read -r _ dev family address rest; do
        case $dev in
            docker*|br-*|veth*|virbr*|cni*|flannel*|cali*|lxcbr*|podman*) continue ;;
        esac
        case " $rest " in
            *" temporary "*|*" deprecated "*|*" tentative "*) continue ;;
        esac
        case $family in
            inet|inet6) emit addr "$dev" "$address" ;;
        esac
    done
else
    emit missing "Adressen"
fi

# --- Datenträger ---------------------------------------------------------------------------
# Lokale Dateisysteme mit Größe und frei in Byte (-l, ohne Netzlaufwerke).
if df -P -B1 -T -l >/dev/null 2>&1; then
    df -P -B1 -T -l 2>/dev/null | awk 'NR > 1 {print $2 "\t" $3 "\t" $5 "\t" $7 "\t" $1}' |
        while IFS='	' read -r fstype size avail mount source; do
            case $fstype in
                tmpfs|devtmpfs|overlay|squashfs|efivarfs|ramfs|nsfs|autofs|proc|sysfs|fuse*) continue ;;
            esac
            # Eingebundene einzelne Dateien (in Containern z. B. /etc/hosts) sind kein Laufwerk.
            [ -d "$mount" ] || continue
            emit disk "$mount" "$fstype" "$size" "$avail" "$source"
        done
else
    emit missing "Datenträger"
fi

# --- Software ------------------------------------------------------------------------------
if have dpkg-query; then
    # Installationsdatum: letzte Änderung der Dateiliste des Pakets (ohne root lesbar).
    find /var/lib/dpkg/info -maxdepth 1 -name '*.list' -printf '%f\t%TY-%Tm-%Td\n' 2>/dev/null |
        while IFS='	' read -r file day; do
            emit pkgdate "${file%.list}" "$day"
        done
    dpkg-query -W -f='${db:Status-Abbrev}\t${binary:Package}\t${Version}\t${Maintainer}\n' 2>/dev/null |
        while IFS='	' read -r status package version maintainer; do
            case $status in
                ii*) emit pkg "$package" "$version" "$maintainer" "" ;;
            esac
        done
    newest=$(find /var/lib/dpkg/info -maxdepth 1 -name '*.list' -printf '%T@\n' 2>/dev/null | sort -n | tail -n 1)
    emit os last_change "${newest%.*}"
elif have rpm; then
    rpm -qa --qf '%{NAME}\t%|EPOCH?{%{EPOCH}:}:{}|%{VERSION}-%{RELEASE}\t%{VENDOR}\t%{INSTALLTIME}\n' 2>/dev/null |
        while IFS='	' read -r package version vendor installed; do
            case $package in
                gpg-pubkey) continue ;;
            esac
            emit pkg "$package" "$version" "$vendor" "$installed"
        done
    emit os last_change "$(rpm -qa --qf '%{INSTALLTIME}\n' 2>/dev/null | sort -n | tail -n 1)"
else
    emit missing "Software"
fi

# --- Dienste -------------------------------------------------------------------------------
# Nur mit laufendem systemd (in Containern oft nicht).
if have systemctl && [ -d /run/systemd/system ]; then
    systemctl list-unit-files --type=service --no-legend --no-pager 2>/dev/null |
        while read -r unit state rest; do
            case $unit in
                *@.service) continue ;;
            esac
            emit unitfile "$unit" "$state"
        done
    systemctl list-units --type=service --all --no-legend --no-pager --plain 2>/dev/null |
        while read -r unit load active sub description; do
            emit unit "$unit" "$load" "$active" "$sub" "$description"
        done
else
    emit missing "Dienste"
fi

# --- Laufzeiten (seit Portal 3.72.0) -------------------------------------------------------
# PHP, Java und .NET. Gelesen werden nur Dateien und Verzeichnisse; keine der Laufzeiten wird
# gestartet, auch nicht für ihre Versionsangabe. PHP selbst ergibt sich aus den Paketen oben;
# hier steht nur, wodurch es genutzt wird. Die Zeile "rt done" am Ende sagt dem Portal, dass
# dieser Teil gelaufen ist: Ohne Fund heißt es dann "keine" statt "nicht gelesen".

# Java: Jede Installation trägt eine Datei release mit Version und Hersteller.
release_value() {
    sed -n "s/^$2=//p" "$1" 2>/dev/null | head -n 1 | tr -d '"'
}
for release in /usr/lib/jvm/*/release /usr/java/*/release /opt/*/release /opt/*/*/release /usr/local/*/release; do
    [ -r "$release" ] || continue
    grep -Eq '^JAVA_(RUNTIME_)?VERSION=' "$release" 2>/dev/null || continue
    dir=${release%/release}
    # Verweise (default-java, java-17-openjdk) zeigen auf eine Installation, die schon zählt.
    [ -L "$dir" ] && continue
    emit rt java "$dir" "$(release_value "$release" IMPLEMENTOR)" \
        "$(release_value "$release" JAVA_VERSION)" "$(release_value "$release" JAVA_RUNTIME_VERSION)"
done

# .NET: je Version ein Ordner unter shared/Microsoft.NETCore.App.
for base in /usr/lib/dotnet/shared /usr/lib64/dotnet/shared /usr/share/dotnet/shared /opt/dotnet/shared; do
    [ -L "${base%/shared}" ] && continue
    [ -d "$base/Microsoft.NETCore.App" ] || continue
    for dir in "$base/Microsoft.NETCore.App"/*/; do
        [ -d "$dir" ] || continue
        version=${dir%/}
        emit rt dotnet "$base/Microsoft.NETCore.App" "${version##*/}"
    done
done

# PHP-FPM: Pools je Zweig (Debian: /etc/php/8.2/fpm/pool.d), ohne Zweig (Red-Hat-Familie:
# /etc/php-fpm.d) oder je Zweig eines weiteren Repositories (/etc/opt/remi/php83/php-fpm.d).
for pool in /etc/php/*/fpm/pool.d; do
    ls "$pool"/*.conf >/dev/null 2>&1 || continue
    branch=${pool#/etc/php/}
    emit rt phpfpm "${branch%%/*}"
done
if ls /etc/php-fpm.d/*.conf >/dev/null 2>&1; then
    emit rt phpfpm ""
fi
for pool in /etc/opt/remi/php[0-9][0-9]/php-fpm.d; do
    ls "$pool"/*.conf >/dev/null 2>&1 || continue
    branch=${pool#/etc/opt/remi/php}
    branch=${branch%%/*}
    emit rt phpfpm "${branch%?}.${branch#?}"
done

# PHP als Modul des Apache: eingeschaltet (Debian) bzw. als Datei vorhanden (Red-Hat-Familie).
for module in /etc/apache2/mods-enabled/php*.load; do
    [ -e "$module" ] || continue
    branch=${module##*/php}
    emit rt phpmod "${branch%.load}"
done
if ls /etc/httpd/modules/libphp*.so >/dev/null 2>&1; then
    emit rt phpmod ""
fi

# Welches PHP die Kommandozeile ohne Angabe nimmt (Debian: Verweis über /etc/alternatives).
if [ -L /usr/bin/php ]; then
    emit rt phpcli "$(readlink -f /usr/bin/php 2>/dev/null)"
fi

# Container: nur, dass es sie gibt. Ihr Inhalt wird nicht inventarisiert.
have docker && emit rt container docker
have podman && emit rt container podman
emit rt done

emit end
