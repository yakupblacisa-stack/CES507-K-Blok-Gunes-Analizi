
import streamlit as st
import math
from datetime import timedelta
import pvlib
from pvlib.iotools import get_pvgis_hourly
import pandas as pd
import altair as alt
import plotly.graph_objects as go
from shapely.geometry import Polygon, Point, box
from shapely.affinity import translate
from shapely.ops import unary_union
import xml.etree.ElementTree as ET


# 3. Aşama - Gölge analizi için yerel koordinat dönüşümü
def koordinat_metreye(enlem, boylam):
    referans_enlem = 40.995997
    referans_boylam = 29.065936

    x = (
        (boylam - referans_boylam)
        * 111320
        * math.cos(math.radians(referans_enlem))
    )

    y = (enlem - referans_enlem) * 111320

    return x, y

# KML dosyasındaki bina sınırlarını Shapely poligonlarına dönüştür
def kml_poligonlarini_oku(dosya_yolu):
    agac = ET.parse(dosya_yolu)
    kok = agac.getroot()

    poligonlar = {}

    for yer in kok.findall(".//{*}Placemark"):
        ad = yer.find("{*}name")
        koordinatlar = yer.find(
            ".//{*}outerBoundaryIs/{*}LinearRing/{*}coordinates"
        )

        if ad is None or koordinatlar is None:
            continue

        noktalar = []

        for nokta in koordinatlar.text.strip().split():
            boylam, enlem = map(float, nokta.split(",")[:2])
            x, y = koordinat_metreye(enlem, boylam)
            noktalar.append((x, y))

        if len(noktalar) >= 3:
            poligonlar[ad.text.strip()] = Polygon(noktalar)

    return poligonlar


# K Blok ve 5 komşu binanın gerçek sınırlarını yükle
bina_poligonlari = kml_poligonlarini_oku("KBlok_Tum_Binalar_TAM.kml")
cati_21m_poligonu = kml_poligonlarini_oku("KBlok_21m_Bakim_Alani.kml")
cati_18m_poligonu = kml_poligonlarini_oku("KBlok_18m_Panel_Alani.kml")
print("21 m bakım alanı:", list(cati_21m_poligonu.keys()))
print("18 m panel alanı:", list(cati_18m_poligonu.keys()))
cati_18m_panel_alani = cati_18m_poligonu["K Blok - 18m Panel Alanı"]
print("18m_ALAN_KONTROL:", round(cati_18m_panel_alani.area, 2), flush=True)
print("Yüklenen poligon sayısı:", len(bina_poligonlari))
cati_21m_bakim_alani = cati_21m_poligonu["K Blok - 21m Bakım Alanı"]
print("Poligon isimleri:", list(bina_poligonlari.keys()))

# Bina sınırlarından zemin üzerindeki gölge alanını hesapla
def golge_alani_hesapla(bina_poligonu, bina_yuksekligi,
                       gunes_yuksekligi, golge_azimutu,
                       alici_yuksekligi=0.0):

    if gunes_yuksekligi <= 0:
        return Polygon()

    
    yukseklik_farki = bina_yuksekligi - alici_yuksekligi

    if yukseklik_farki <= 0:
        return Polygon()

    golge_uzunlugu = yukseklik_farki / math.tan(
        math.radians(gunes_yuksekligi)
    )


    dx = golge_uzunlugu * math.sin(
        math.radians(golge_azimutu)
    )
    dy = golge_uzunlugu * math.cos(
        math.radians(golge_azimutu)
    )

    kaydirilmis_poligon = translate(
        bina_poligonu, xoff=dx, yoff=dy
    )

    parcalar = [bina_poligonu, kaydirilmis_poligon]
    kose_noktalari = list(bina_poligonu.exterior.coords)

    for i in range(len(kose_noktalari) - 1):
        x1, y1 = kose_noktalari[i]
        x2, y2 = kose_noktalari[i + 1]

        golge_parcasi = Polygon([
            (x1, y1),
            (x2, y2),
            (x2 + dx, y2 + dy),
            (x1 + dx, y1 + dy)
        ])

        parcalar.append(golge_parcasi)

    return unary_union(parcalar)


# Duffie ve Beckman - Denklem 1.6.1a
def deklinasyon_hesapla(tarih):
    n = tarih.timetuple().tm_yday

    delta = 23.45 * math.sin(
        math.radians(360 * (284 + n) / 365)
    )

    return delta

    # Duffie ve Beckman - Denklem 1.5.2 ve 1.5.3
def gunes_zamani_hesapla(tarih, saat, boylam, dakika=0):
    n = tarih.timetuple().tm_yday

    B = math.radians(360 * (n - 1) / 365)

    E = 229.2 * (
        0.000075
        + 0.001868 * math.cos(B)
        - 0.032077 * math.sin(B)
        - 0.014615 * math.cos(2 * B)
        - 0.04089 * math.sin(2 * B)
    )

    # Türkiye: UTC+3, standart meridyen 45 derece doğu
    zaman_duzeltmesi = 4 * (boylam - 45) + E

    gunes_saati = saat + dakika / 60 + zaman_duzeltmesi / 60

    return gunes_saati

# Duffie ve Beckman - Saat açısı
def saat_acisi_hesapla(gunes_saati):
    omega = 15 * (gunes_saati - 12)
    return omega
# Duffie ve Beckman - Denklem 1.6.5
def zenit_acisi_hesapla(enlem, delta, omega):
    phi = math.radians(enlem)
    delta_rad = math.radians(delta)
    omega_rad = math.radians(omega)

    cos_zenit = (
        math.sin(phi) * math.sin(delta_rad)
        + math.cos(phi) * math.cos(delta_rad) * math.cos(omega_rad)
    )

    cos_zenit = max(-1, min(1, cos_zenit))

    zenit = math.degrees(math.acos(cos_zenit))

    return zenit
# pvlib ile güneş konumu hesaplama
def pvlib_gunes_konumu(tarih, saat, enlem, boylam):

    zaman = pd.DatetimeIndex([
        pd.Timestamp(tarih) + pd.Timedelta(hours=saat)
    ]).tz_localize("Europe/Istanbul")

    konum = pvlib.solarposition.get_solarposition(
        zaman,
        latitude=enlem,
        longitude=boylam
    )

    zenit = float(konum["zenith"].iloc[0])
    yukseklik = float(konum["elevation"].iloc[0])

    # pvlib: kuzey 0° → Kitap: güney 0°
    azimut = float(konum["azimuth"].iloc[0]) - 180

    return zenit, yukseklik, azimut

# Duffie ve Beckman - Güneş yüksekliği açısı
def gunes_yuksekligi_hesapla(zenit):
    alfa = 90 - zenit
    
    return alfa

# Duffie ve Beckman - Denklem 1.6.6
# Güney 0°, doğu negatif, batı pozitif

def gunes_azimutu_hesapla(enlem, delta, omega, zenit):
    phi = math.radians(enlem)
    delta_rad = math.radians(delta)
    zenit_rad = math.radians(zenit)

    pay = (
        math.cos(zenit_rad) * math.sin(phi)
        - math.sin(delta_rad)
    )

    payda = math.sin(zenit_rad) * math.cos(phi)

    if abs(payda) < 1e-10:
        return None

    oran = max(-1, min(1, pay / payda))

    aci = math.degrees(math.acos(oran))

    omega = (omega + 180) % 360 - 180

    if omega < 0:
        azimut = -aci
    else:
        azimut = aci

    return azimut

def cephe_gelis_acisi_hesapla(gunes_yuksekligi, gunes_azimutu, cephe_azimutu):
    alpha = math.radians(gunes_yuksekligi)
    gamma_s = math.radians(gunes_azimutu + 180)
    gamma_c = math.radians(cephe_azimutu)

    cos_theta = math.cos(alpha) * math.cos(gamma_s - gamma_c)
    cos_theta = max(-1.0, min(1.0, cos_theta))

    return math.degrees(math.acos(cos_theta))

# K Blok cephe yönleri: KML'deki dış duvar kenarlarının
# uzunluk ağırlıklı ortalaması (kuzey = 0°, saat yönünde)
cephe_yonleri = {
    "Kuzeydoğu": 25.6,
    "Güneydoğu": 113.8,
    "Güneybatı": 203.0,
    "Kuzeybatı": 295.6
}

def pvlib_cephe_gelis_acisi_hesapla(zenit, azimut, cephe_azimutu):
    return float(
        pvlib.irradiance.aoi(
            surface_tilt=90,
            surface_azimuth=cephe_azimutu,
            solar_zenith=zenit,
            solar_azimuth=azimut % 360
        )
    )

st.set_page_config(page_title="K Blok Güneş Analizi", layout="wide")
st.markdown("""
<style>
/* Genel arka plan */
.stApp {
    background-color: #0F172A;
    color: #F8FAFC;
}

/* Ana başlıklar */
h1, h2, h3 {
    color: #FACC15 !important;
}

/* Normal metinler */
p, label {
    color: #E2E8F0;
}

/* Butonlar */
.stButton > button {
    background-color: #FACC15;
    color: #0F172A !important;
    border: none;
    border-radius: 10px;
    font-weight: 700;
}
.stButton > button p {
    color: #0F172A !important;
}
.stButton > button:hover {
    background-color: #FDE047;
    color: #0F172A;
}

/* Yan menü */
[data-testid="stSidebar"] {
    background-color: #172554;
}

/* Veri tabloları */
[data-testid="stDataFrame"] {
    border: 1px solid #334155;
    border-radius: 10px;
}
/* Sekme başlıkları */
[role="tablist"] {
    display: flex !important;
    gap: 8px !important;
}

/* Sekme kutuları */
[role="tab"] {
    flex: 1 !important;
    background: #082447 !important;
    border: 1px solid #164675 !important;
    border-radius: 7px !important;
    min-height: 50px !important;
    padding: 12px 18px !important;
    color: #CBD5E1 !important;
}

/* Sekme yazıları */
[role="tab"] p {
    font-size: 18px !important;
    font-weight: 700 !important;
}

/* Aktif sekme */
[role="tab"][aria-selected="true"] {
    background: #102F4B !important;
    border: 2px solid #FACC15 !important;
    color: #FACC15 !important;
}

/* Alt çizgi */
[role="tab"] .react-aria-SelectionIndicator {
    display: none !important;
}
/* Dört cephe seçim butonu */
div[data-testid="stSegmentedControl"] [data-baseweb="button-group"] {
    display: flex !important;
    width: 100% !important;
    gap: 8px !important;
}

div[data-testid="stSegmentedControl"] [role="radio"] {
    flex: 1 !important;
    min-height: 48px !important;
    background: #102440 !important;
    border: 1px solid #24517A !important;
    border-radius: 7px !important;
    color: #FFFFFF !important;
    font-weight: 700 !important;
}

div[data-testid="stSegmentedControl"] [role="radio"][aria-checked="true"] {
    background: #17354F !important;
    border: 2px solid #FACC15 !important;
    color: #FACC15 !important;
}

div[data-testid="stSegmentedControl"] [role="radio"] p {
    color: inherit !important;
    font-size: 16px !important;
    font-weight: 700 !important;
}
</style>
""", unsafe_allow_html=True)
st.title("☀️ K Blok Güneş Enerjisi Analiz Paneli")

st.write("Güneş açısı hesaplama uygulamasına hoş geldiniz.")
st.markdown("### 📍 Konum ve Tarih Seçimi")
col1, col2, tarih_col, buton_col = st.columns([1, 1, 1.5, 1])

with col1:
    enlem = st.number_input("📍 Enlem", value=40.995997, format="%.6f")

with col2:
    boylam = st.number_input("🧭 Boylam", value=29.065936, format="%.6f")

with tarih_col:
    tarih_araligi = st.date_input(
        "📅 Hesaplama Tarih Aralığı",
        value=()
    )
    if "hesaplama_yapildi" not in st.session_state:
     st.session_state.hesaplama_yapildi = False

with buton_col:
    st.markdown("<div style='height: 27px'></div>", unsafe_allow_html=True)
    hesapla = st.button(
        "☀️ Güneş Açılarını Hesapla",
        use_container_width=True
    )
    # Ana analiz kademeleri

kademe1, kademe2, kademe3, golge_detay,kademe4,kademe5 = st.tabs([
    "☀️ 1. Kademe: Güneş Açıları",
    "📊 2. Kademe: Işınım Karşılaştırması",
    "🌳 3. Kademe: Gölge Analizi",
    "📉 3. Kademe: Detaylı Gölge ve Enerji Kaybı",
    "🏢 4. Kademe: Çatı GES  Analizi",
    "⚡ 5. Kademe: nSEB Analizi"
])

if hesapla:
    st.session_state.hesaplama_yapildi = True

if st.session_state.hesaplama_yapildi:

    if len(tarih_araligi) != 2:
        st.warning("Lütfen başlangıç ve bitiş tarihlerini seçin.")

    else:
        baslangic, bitis = tarih_araligi
        sonuclar = []
        pvgis_verileri = pd.DataFrame()
        # Secilen tarih araligi icin PVGIS verilerini al

        
        try:
            with st.spinner("PVGIS verileri aliniyor..."):

                yillik_veriler = []

                for yil in range(baslangic.year, bitis.year + 1):

                    veri, bilgi = get_pvgis_hourly(
                        latitude=enlem,
                        longitude=boylam,
                        start=yil,
                        end=yil,
                        components=True,
                        surface_tilt=0
                    )

                    yillik_veriler.append(veri)

                pvgis_verileri = pd.concat(yillik_veriler)

                # UTC saatlerini Turkiye saatine cevir
                pvgis_verileri.index = (
                    pvgis_verileri.index.tz_convert("Europe/Istanbul")
                )

                # Yalnizca secilen tarihleri tut
                pvgis_verileri = pvgis_verileri[
                    (pvgis_verileri.index.date >= baslangic)
                    & (pvgis_verileri.index.date <= bitis)
                ]

            st.success("PVGIS verileri basariyla alindi!")

        except Exception as hata:
            st.warning(f"PVGIS verileri alinamadi: {hata}")

        gun = baslangic

        while gun <= bitis:
            delta = deklinasyon_hesapla(gun)

            for saat in range(24):
                gunes_saati = gunes_zamani_hesapla(gun, saat, boylam)
                omega = saat_acisi_hesapla(gunes_saati)
                zenit = zenit_acisi_hesapla(enlem, delta, omega)
                alfa = gunes_yuksekligi_hesapla(zenit)
                azimut = gunes_azimutu_hesapla(enlem, delta, omega, zenit)
                pv_zenit, pv_yukseklik, pv_azimut = pvlib_gunes_konumu(
                gun, saat, enlem, boylam)
                if alfa > 0:
                 gunes_durumu = "☀️ Gündüz"
                elif alfa < 0:
                 gunes_durumu = "🌙 Gece"
                else:
                 gunes_durumu = "🌅 Ufukta"
                 
                cephe_acilari = {}

                for cephe_adi, cephe_azimutu in cephe_yonleri.items():
                        cephe_acilari[f"{cephe_adi} Geliş Açısı (°)"] = round(
                            cephe_gelis_acisi_hesapla(alfa, azimut, cephe_azimutu), 2
                        ) if azimut is not None and alfa > 0 else None

                        cephe_acilari[f"pvlib {cephe_adi} Geliş Açısı (°)"] = round(
                            pvlib_cephe_gelis_acisi_hesapla(
                                pv_zenit, pv_azimut + 180, cephe_azimutu
                            ), 2
                        ) if pv_yukseklik > 0 else None
                        
                        bizim_aci = cephe_acilari[f"{cephe_adi} Geliş Açısı (°)"]
                        pvlib_aci = cephe_acilari[f"pvlib {cephe_adi} Geliş Açısı (°)"]

                        cephe_acilari[f"{cephe_adi} Fark (°)"] = (
                            round(abs(bizim_aci - pvlib_aci), 2)
                            if bizim_aci is not None and pvlib_aci is not None
                            else None
                        )


                sonuclar.append({
                    "Tarih": gun,
                    "Saat (Türkiye)": f"{saat:02d}:00",
                    "Deklinasyon Açısı (δ)": round(delta, 2),
                    "Saat Açısı (ω)": round(omega, 2),
                    "Zenit Açısı (θz)": round(zenit, 2),
                    "pvlib Zenit Açısı (θz)": round(pv_zenit, 2),
                    "Zenit Farkı (°)": round(abs(zenit - pv_zenit), 2),
                    "Güneş Yüksekliği (α)": round(alfa, 2),
                    "pvlib Güneş Yüksekliği (α)": round(pv_yukseklik, 2),
                    "Yükseklik Farkı (°)": round(abs(alfa - pv_yukseklik), 2),
                    "Güneş Azimut Açısı (γs)": round(azimut, 2) if azimut is not None else None,
                    "pvlib Güneş Azimut Açısı (γs)": round(pv_azimut, 2),
                    "Azimut Farkı (°)": round(abs((azimut - pv_azimut + 180) % 360 - 180), 2) if azimut is not None else None,
                    "Güneş Durumu": gunes_durumu,
                    **cephe_acilari
                })

            gun += timedelta(days=1)

        st.success("Seçilen tarih aralığı hesaplandı!")
        with kademe1:
                    # GRAFİKLER
            st.markdown("### 📈 Güneş Açısı Grafikleri")

            tablo = pd.DataFrame(sonuclar)
            grafik_verisi = tablo.copy()

            grafik_verisi["TarihSaat"] = pd.to_datetime(
                grafik_verisi["Tarih"].astype(str)
                + " "
                + grafik_verisi["Saat (Türkiye)"]
            )

            grafik_verisi = grafik_verisi.set_index("TarihSaat")
            
            # Yatay eksen: 1 gün seçilirse saat, daha fazlaysa gün gösterilir
            gun_sayisi = grafik_verisi.index.normalize().nunique()

            if gun_sayisi == 1:
                eksen_format = "%H:%M"
                eksen_tick = "hour"
            else:
                eksen_format = "%d.%m"
                eksen_tick = "day"

            ortak_tab, zenit_tab, yukseklik_tab, azimut_tab,cephe_tab = st.tabs([
                "📋 Ortak Güneş Parametreleri",
                "☀️ Zenit Açısı",
                "📈 Güneş Yüksekliği",
                "🧭 Güneş Azimutu",
                "📐 Cephe Geliş Açıları"
            ])
            with ortak_tab:
                st.markdown("#### 📊 Ortak Güneş Parametreleri")

                ortak_tablo = tablo[[
                    "Tarih",
                    "Saat (Türkiye)",
                    "Deklinasyon Açısı (δ)",
                    "Saat Açısı (ω)"
                ]].copy()

                ortak_html = ortak_tablo.to_html(
                    index=False,
                    float_format=lambda x: f"{x:.2f}",
                    classes="gunes-tablosu"
                )

                st.markdown(
                    '<div class="tablo-alani">' + ortak_html + '</div>',
                    unsafe_allow_html=True
                )
            
            with zenit_tab:
                zenit_verisi = grafik_verisi[[
                    "Zenit Açısı (θz)",
                    "pvlib Zenit Açısı (θz)"
                ]].reset_index()

                zenit_verisi = zenit_verisi.melt(
                    id_vars="TarihSaat",
                    var_name="Kaynak",
                    value_name="Açı"
                )

                zenit_verisi["Kaynak"] = zenit_verisi["Kaynak"].replace({
                    "Zenit Açısı (θz)": "Hesaplanan Zenit Açısı (θz)",
                    "pvlib Zenit Açısı (θz)": "pvlib Zenit Açısı (θz)"
                })

                zenit_grafik = (
                    alt.Chart(zenit_verisi)
                    .mark_line()
                    .encode(
                        x=alt.X(
                            "TarihSaat:T",
                            title="Tarih / Saat",
                           axis=alt.Axis(
                                format=eksen_format,
                                labelColor="#FFFFFF",
                                tickCount=eksen_tick,
                                labelAngle=0,
                                grid=False
                            )
                        ),
                        y=alt.Y(
                            "Açı:Q",
                            title="Zenit Açısı (°)",
                            axis=alt.Axis(labelColor="#FFFFFF")
                        ),
                        color=alt.Color(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Zenit Açısı (θz)", "pvlib Zenit Açısı (θz)"],
                                range=["#EF4444", "#38BDF8"]
                            ),
                            legend=alt.Legend(
                                title=None,
                                labelColor="#FFFFFF",
                                orient="bottom"
                            )
                        ),
                        strokeDash=alt.StrokeDash(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Zenit Açısı (θz)", "pvlib Zenit Açısı (θz)"],
                                range=[[1, 0], [6, 4]]
                            ),
                            legend=None
                        ),
                        size=alt.Size(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Zenit Açısı (θz)", "pvlib Zenit Açısı (θz)"],
                                range=[4, 2]
                            ),
                            legend=None
                        ),
                        tooltip=[
                            alt.Tooltip(
                                "TarihSaat:T",
                                title="Tarih",
                                format="%d.%m.%Y %H:%M"
                            ),
                            alt.Tooltip("Kaynak:N", title="Hesaplama"),
                            alt.Tooltip("Açı:Q", title="Açı (°)", format=".2f")
                        ]
                    )
                    .properties(
                        height=450,
                        background="#1E293B",
                        padding={"top": 20, "bottom": 10, "left": 10, "right": 10}
                    )
                    .configure_view(stroke=None)
                    .configure_axis(
                        titleColor="#FFFFFF",
                        gridColor="#475569",
                        domainColor="#64748B",
                        tickColor="#64748B"
                    )
                )

                st.altair_chart(zenit_grafik, use_container_width=True)
                st.markdown("#### 📊 Zenit Açısı Karşılaştırma Tablosu")

                zenit_tablo = tablo[[
                    "Tarih",
                    "Saat (Türkiye)",
                    "Zenit Açısı (θz)",
                    "pvlib Zenit Açısı (θz)",
                    "Zenit Farkı (°)"
                ]].copy()

                zenit_tablo = zenit_tablo.rename(columns={
                        "Zenit Açısı (θz)": "Hesaplanan Zenit Açısı (θz) (°)",
                        "pvlib Zenit Açısı (θz)": "pvlib Zenit Açısı (θz) (°)",
                        "Zenit Farkı (°)": "Zenit Farkı (°)"
})

                zenit_html = zenit_tablo.to_html(
                    index=False,
                    float_format=lambda x: f"{x:.2f}",
                    classes="gunes-tablosu"
                )

                st.markdown(
                    '<div class="tablo-alani">' + zenit_html + '</div>',
                    unsafe_allow_html=True
                )

            with yukseklik_tab:
                yukseklik_verisi = grafik_verisi[[
                    "Güneş Yüksekliği (α)",
                    "pvlib Güneş Yüksekliği (α)"
                ]].reset_index()

                yukseklik_verisi = yukseklik_verisi.melt(
                    id_vars="TarihSaat",
                    var_name="Kaynak",
                    value_name="Açı"
                )

                yukseklik_verisi["Kaynak"] = yukseklik_verisi["Kaynak"].replace({
                    "Güneş Yüksekliği (α)": "Hesaplanan Güneş Yüksekliği (α)",
                    "pvlib Güneş Yüksekliği (α)": "pvlib Güneş Yüksekliği (α)"
                })

                yukseklik_grafik = (
                    alt.Chart(yukseklik_verisi)
                    .mark_line()
                    .encode(
                        x=alt.X(
                            "TarihSaat:T",
                            title="Tarih / Saat",
                            axis=alt.Axis(
                                format=eksen_format,
                                labelColor="#FFFFFF",
                                tickCount=eksen_tick,
                                labelAngle=0,
                                grid=False
                            )
                        ),
                        y=alt.Y(
                            "Açı:Q",
                            title="Güneş Yüksekliği (°)",
                            axis=alt.Axis(labelColor="#FFFFFF")
                        ),
                        color=alt.Color(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Yüksekliği (α)", "pvlib Güneş Yüksekliği (α)"],
                                range=["#EF4444", "#38BDF8"]
                            ),
                            legend=alt.Legend(
                                title=None,
                                labelColor="#FFFFFF",
                                orient="bottom"
                            )
                        ),
                        strokeDash=alt.StrokeDash(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Yüksekliği (α)", "pvlib Güneş Yüksekliği (α)"],
                                range=[[1, 0], [6, 4]]
                            ),
                            legend=None
                        ),
                        size=alt.Size(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Yüksekliği (α)", "pvlib Güneş Yüksekliği (α)"],
                                range=[4, 2]
                            ),
                            legend=None
                        ),
                        tooltip=[
                            alt.Tooltip(
                                "TarihSaat:T",
                                title="Tarih / Saat",
                                format="%d.%m.%Y %H:%M"
                            ),
                            alt.Tooltip("Kaynak:N", title="Hesaplama"),
                            alt.Tooltip("Açı:Q", title="Açı (°)", format=".2f")
                        ]
                    )
                    .properties(
                        height=450,
                        background="#1E293B",
                        padding={"top": 20, "bottom": 10, "left": 10, "right": 10}
                    )
                    .configure_view(stroke=None)
                    .configure_axis(
                        titleColor="#FFFFFF",
                        gridColor="#475569",
                        domainColor="#64748B",
                        tickColor="#64748B"
                    )
                )

                st.altair_chart(yukseklik_grafik, use_container_width=True)
                st.markdown("#### 📊 Güneş Yüksekliği Karşılaştırma Tablosu")

                yukseklik_tablo = tablo[[
                    "Tarih",
                    "Saat (Türkiye)",
                    "Güneş Yüksekliği (α)",
                    "pvlib Güneş Yüksekliği (α)",
                    "Yükseklik Farkı (°)",
                    "Güneş Durumu"
                ]].copy()

                yukseklik_tablo = yukseklik_tablo.rename(columns={
                    "Güneş Yüksekliği (α)": "Hesaplanan Güneş Yüksekliği (α, °)",
                    "pvlib Güneş Yüksekliği (α)": "pvlib Güneş Yüksekliği (α, °)"
                })

                yukseklik_html = yukseklik_tablo.to_html(
                    index=False,
                    float_format=lambda x: f"{x:.2f}",
                    classes="gunes-tablosu"
                )

                st.markdown(
                    '<div class="tablo-alani">' + yukseklik_html + '</div>',
                    unsafe_allow_html=True
                )

       

            with azimut_tab:
                azimut_verisi = grafik_verisi[[
                    "Güneş Azimut Açısı (γs)",
                    "pvlib Güneş Azimut Açısı (γs)"
                ]].reset_index()

                azimut_verisi = azimut_verisi.melt(
                    id_vars="TarihSaat",
                    var_name="Kaynak",
                    value_name="Açı"
                )

                azimut_verisi["Kaynak"] = azimut_verisi["Kaynak"].replace({
                    "Güneş Azimut Açısı (γs)": "Hesaplanan Güneş Azimutu (γs)",
                    "pvlib Güneş Azimut Açısı (γs)": "pvlib Güneş Azimutu (γs)"
                })

                azimut_grafik = (
                    alt.Chart(azimut_verisi)
                    .mark_line()
                    .encode(
                        x=alt.X(
                            "TarihSaat:T",
                            title="Tarih / Saat",
                            axis=alt.Axis(
                                format=eksen_format,
                                labelColor="#FFFFFF",
                                tickCount=eksen_tick,
                                labelAngle=0,
                                grid=False
                            )
                        ),
                        y=alt.Y(
                            "Açı:Q",
                            title="Güneş Azimut Açısı (°)",
                            scale=alt.Scale(domain=[-180, 180]),
                            axis=alt.Axis(labelColor="#FFFFFF")
                        ),
                        color=alt.Color(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Azimutu (γs)", "pvlib Güneş Azimutu (γs)"],
                                range=["#EF4444", "#38BDF8"]
                            ),
                            legend=alt.Legend(
                                title=None,
                                labelColor="#FFFFFF",
                                orient="bottom"
                            )
                        ),
                        strokeDash=alt.StrokeDash(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Azimutu (γs)", "pvlib Güneş Azimutu (γs)"],
                                range=[[1, 0], [6, 4]]
                            ),
                            legend=None
                        ),
                        size=alt.Size(
                            "Kaynak:N",
                            scale=alt.Scale(
                                domain=["Hesaplanan Güneş Azimutu (γs)", "pvlib Güneş Azimutu (γs)"],
                                range=[4, 2]
                            ),
                            legend=None
                        ),
                        tooltip=[
                            alt.Tooltip(
                                "TarihSaat:T",
                                title="Tarih / Saat",
                                format="%d.%m.%Y %H:%M"
                            ),
                            alt.Tooltip("Kaynak:N", title="Hesaplama"),
                            alt.Tooltip("Açı:Q", title="Açı (°)", format=".2f")
                        ]
                    )
                    .properties(
                        height=450,
                        background="#1E293B",
                        padding={
                            "top": 20,
                            "bottom": 10,
                            "left": 10,
                            "right": 10
                        }
                    )
                    .configure_view(stroke=None)
                    .configure_axis(
                        titleColor="#FFFFFF",
                        gridColor="#475569",
                        domainColor="#64748B",
                        tickColor="#64748B"
                    )
                )

                st.altair_chart(
                    azimut_grafik,
                    use_container_width=True
                )
                st.markdown("#### 📊 Güneş Azimutu Karşılaştırma Tablosu")

                azimut_tablo = tablo[[
                    "Tarih",
                    "Saat (Türkiye)",
                    "Güneş Azimut Açısı (γs)",
                    "pvlib Güneş Azimut Açısı (γs)",
                    "Azimut Farkı (°)"
                ]].copy()

                azimut_tablo = azimut_tablo.rename(columns={
                    "Güneş Azimut Açısı (γs)": "Hesaplanan Güneş Azimutu (γs, °)",
                    "pvlib Güneş Azimut Açısı (γs)": "pvlib Güneş Azimutu (γs, °)"
                })

                azimut_html = azimut_tablo.to_html(
                    index=False,
                    float_format=lambda x: f"{x:.2f}",
                    classes="gunes-tablosu",
                    na_rep="—"
                )

                st.markdown(
                    '<div class="tablo-alani">' + azimut_html + '</div>',
                    unsafe_allow_html=True
                )
            csv_verisi = tablo.to_csv(index=False).encode("utf-8-sig")

             # SONUÇ TABLOSU

            st.markdown("""
            <style>
            .tablo-alani {
                max-height: 600px;
                overflow: auto;
                border-radius: 10px;
                border: 1px solid #64748B;
            }

            table.gunes-tablosu {
                width: 100%;
                border-collapse: collapse;
                white-space: nowrap;
                font-size: 14px;
            }

            table.gunes-tablosu th {
                background-color: #FACC15;
                color: #000000;
                padding: 12px;
                border: 1px solid #64748B;
                position: sticky;
                top: 0;
                z-index: 1;
            }

            table.gunes-tablosu td {
                background-color: #1E293B;
                color: #FFFFFF;
                padding: 10px;
                border: 1px solid #64748B;
            }
            </style>
            """, unsafe_allow_html=True)
        
            # CEPHE GELİŞ AÇISI TABLOSU
            cephe_sutunlari = ["Tarih", "Saat (Türkiye)"]

            for ad in cephe_yonleri:
                cephe_sutunlari.extend([
                    f"{ad} Geliş Açısı (°)",
                    f"pvlib {ad} Geliş Açısı (°)",
                    f"{ad} Fark (°)"
                ])



            cephe_tablosu = tablo[cephe_sutunlari]
            
            with cephe_tab:
                st.markdown("#### 📐 K Blok Cephe Geliş Açıları")

                
                # Dört cephe tek grafikte: hesaplanan (düz) ve pvlib (kesikli)
                dort_cephe_listesi = []

                for cephe_adi in cephe_yonleri:
                    for kaynak, sutun in [
                        ("Hesaplanan", f"{cephe_adi} Geliş Açısı (°)"),
                        ("pvlib", f"pvlib {cephe_adi} Geliş Açısı (°)")
                    ]:
                        parca = grafik_verisi[[sutun]].reset_index()
                        parca.columns = ["TarihSaat", "Açı"]
                        parca["Cephe"] = cephe_adi
                        parca["Kaynak"] = kaynak
                        dort_cephe_listesi.append(parca)

                dort_cephe_verisi = pd.concat(dort_cephe_listesi, ignore_index=True)

                dort_cephe_grafik = (
                    alt.Chart(dort_cephe_verisi)
                    .mark_line(strokeWidth=3)
                    .encode(
                        x=alt.X(
                            "TarihSaat:T",
                            title="Tarih / Saat",
                            axis=alt.Axis(format=eksen_format, labelColor="#FFFFFF",
                                          tickCount=eksen_tick, labelAngle=0, grid=False)
                        ),
                        y=alt.Y(
                            "Açı:Q",
                            title="Cephe Geliş Açısı (°)",
                            axis=alt.Axis(labelColor="#FFFFFF")
                        ),
                        color=alt.Color(
                            "Cephe:N",
                            scale=alt.Scale(
                                domain=list(cephe_yonleri),
                                range=["#38BDF8", "#FACC15", "#EF4444", "#22C55E"]
                            ),
                            legend=alt.Legend(title="Cephe", labelColor="#FFFFFF",
                                              titleColor="#FFFFFF", orient="bottom")
                        ),
                        strokeDash=alt.StrokeDash(
                            "Kaynak:N",
                            scale=alt.Scale(domain=["Hesaplanan", "pvlib"], range=[[1, 0], [6, 4]]),
                            legend=alt.Legend(title="Hesaplama", labelColor="#FFFFFF",
                                              titleColor="#FFFFFF", orient="bottom")
                        ),
                        tooltip=[
                            alt.Tooltip("TarihSaat:T", title="Tarih", format="%d.%m.%Y %H:%M"),
                            alt.Tooltip("Cephe:N", title="Cephe"),
                            alt.Tooltip("Kaynak:N", title="Hesaplama"),
                            alt.Tooltip("Açı:Q", title="Açı (°)", format=".2f")
                        ]
                    )
                    .properties(
                        height=450,
                        background="#1E293B",
                        padding={"top": 20, "bottom": 10, "left": 10, "right": 10}
                    )
                    .configure_view(stroke=None)
                    .configure_axis(
                        titleColor="#FFFFFF",
                        gridColor="#475569",
                        domainColor="#64748B",
                        tickColor="#64748B"
                    )
                )

                st.altair_chart(dort_cephe_grafik, use_container_width=True)

                cephe_sekmeleri = st.tabs([
                    "🧭 Kuzeydoğu",
                    "☀️ Güneydoğu",
                    "🌤️ Güneybatı",
                    "🧭 Kuzeybatı"
                ])

                for sekme, ad in zip(cephe_sekmeleri, cephe_yonleri):
                    with sekme:
                        cephe_grafik_verisi = grafik_verisi[[
                            f"{ad} Geliş Açısı (°)",
                            f"pvlib {ad} Geliş Açısı (°)"
                        ]].reset_index().melt(
                            id_vars="TarihSaat",
                            var_name="Kaynak",
                            value_name="Açı"
                        )

                        cephe_grafik_verisi["Kaynak"] = cephe_grafik_verisi["Kaynak"].replace({
                            f"{ad} Geliş Açısı (°)": "Hesaplanan Geliş Açısı (θ)",
                            f"pvlib {ad} Geliş Açısı (°)": "pvlib Geliş Açısı (θ)"
                        })

                        kaynaklar = ["Hesaplanan Geliş Açısı (θ)", "pvlib Geliş Açısı (θ)"]

                        cephe_grafik = (
                            alt.Chart(cephe_grafik_verisi)
                            .mark_line()
                            .encode(
                                x=alt.X(
                                    "TarihSaat:T",
                                    title="Tarih / Saat",
                                    axis=alt.Axis(format=eksen_format, labelColor="#FFFFFF",
                                                  tickCount=eksen_tick, labelAngle=0, grid=False)
                                ),
                                y=alt.Y(
                                    "Açı:Q",
                                    title=f"{ad} Cephe Geliş Açısı (°)",
                                    axis=alt.Axis(labelColor="#FFFFFF")
                                ),
                                color=alt.Color(
                                    "Kaynak:N",
                                    scale=alt.Scale(domain=kaynaklar, range=["#EF4444", "#38BDF8"]),
                                    legend=alt.Legend(title=None, labelColor="#FFFFFF", orient="bottom")
                                ),
                                strokeDash=alt.StrokeDash(
                                    "Kaynak:N",
                                    scale=alt.Scale(domain=kaynaklar, range=[[1, 0], [6, 4]]),
                                    legend=None
                                ),
                                size=alt.Size(
                                    "Kaynak:N",
                                    scale=alt.Scale(domain=kaynaklar, range=[4, 2]),
                                    legend=None
                                ),
                                tooltip=[
                                    alt.Tooltip("TarihSaat:T", title="Tarih", format="%d.%m.%Y %H:%M"),
                                    alt.Tooltip("Kaynak:N", title="Hesaplama"),
                                    alt.Tooltip("Açı:Q", title="Açı (°)", format=".2f")
                                ]
                            )
                            .properties(
                                height=450,
                                background="#1E293B",
                                padding={"top": 20, "bottom": 10, "left": 10, "right": 10}
                            )
                            .configure_view(stroke=None)
                            .configure_axis(
                                titleColor="#FFFFFF",
                                gridColor="#475569",
                                domainColor="#64748B",
                                tickColor="#64748B"
                            )
                        )

                        st.altair_chart(cephe_grafik, use_container_width=True)
                        secili_tablo = cephe_tablosu[[
                            "Tarih",
                            "Saat (Türkiye)",
                            f"{ad} Geliş Açısı (°)",
                            f"pvlib {ad} Geliş Açısı (°)",
                            f"{ad} Fark (°)"
                        ]].copy()

                        secili_html = secili_tablo.to_html(
                            index=False,
                            float_format=lambda x: f"{x:.2f}",
                            classes="gunes-tablosu",
                            na_rep="—"
                        )

                        st.markdown(
                            '<div class="tablo-alani">' + secili_html + '</div>',
                            unsafe_allow_html=True
                        )

        with kademe2:
            isinim_tab = st.container()
        with isinim_tab:
                    # DORT CEPHE - BIZIM HESAPLAMAMIZ VE PVGIS KARSILASTIRMASI
            st.markdown("### ☀️ K Blok Cephelerine Gelen Toplam Güneş Işınımı Karşılaştırması")

            if not pvgis_verileri.empty:

                karsilastirma_sonuclari = []
                albedo = 0.20

                try:
                    with st.spinner("Dört cephe karşılaştırılıyor..."):

                        for cephe, cephe_azimutu in cephe_yonleri.items():

                            for yil in range(baslangic.year, bitis.year + 1):

                                pv_cephe, _ = get_pvgis_hourly(
                                    latitude=enlem,
                                    longitude=boylam,
                                    start=yil,
                                    end=yil,
                                    components=True,
                                    surface_tilt=90,
                                    surface_azimuth=cephe_azimutu
                                )

                                pv_cephe.index = pv_cephe.index.tz_convert(
                                    "Europe/Istanbul"
                                )

                                ortak_saatler = pvgis_verileri.index.intersection(
                                    pv_cephe.index
                                )

                                for zaman in ortak_saatler:

                                    yatay = pvgis_verileri.loc[zaman]
                                    dusey = pv_cephe.loc[zaman]

                                    tarih = zaman.date()
                                    saat = zaman.hour
                                    dakika = zaman.minute

                                    delta = deklinasyon_hesapla(tarih)
                                    gunes_saati = gunes_zamani_hesapla(
                                        tarih, saat, boylam, dakika
                                    )
                                    omega = saat_acisi_hesapla(gunes_saati)
                                    zenit = zenit_acisi_hesapla(
                                        enlem, delta, omega
                                    )
                                    yukseklik = 90 - zenit
                                    azimut = gunes_azimutu_hesapla(
                                        enlem, delta, omega, zenit
                                    )

                                    GHI = float(
                                        yatay["poa_direct"]
                                        + yatay["poa_sky_diffuse"]
                                    )
                                    DHI = float(yatay["poa_sky_diffuse"])

                                    pv_yukseklik = float(
                                        yatay["solar_elevation"]
                                    )

                                    if pv_yukseklik > 3:
                                        DNI = float(yatay["poa_direct"]) / math.sin(
                                            math.radians(pv_yukseklik)
                                        )
                                    else:
                                        DNI = 0.0

                                    if yukseklik > 0 and azimut is not None:
                                        cos_gelis = (
                                            math.cos(math.radians(yukseklik))
                                            * math.cos(
                                                math.radians(
                                                    azimut + 180 - cephe_azimutu
                                                )
                                            )
                                        )
                                    else:
                                        cos_gelis = 0.0

                                    bizim_dogrudan = DNI * max(0, cos_gelis)
                                    bizim_yayili = DHI / 2
                                    bizim_yansiyan = GHI * albedo / 2

                                    bizim_toplam = (
                                        bizim_dogrudan
                                        + bizim_yayili
                                        + bizim_yansiyan
                                    )

                                    pvgis_toplam = float(
                                        dusey["poa_direct"]
                                        + dusey["poa_sky_diffuse"]
                                        + dusey["poa_ground_diffuse"]
                                    )

                                    karsilastirma_sonuclari.append({
                                        "Tarih / Saat": zaman.strftime("%d.%m.%Y %H:%M"),
                                        "Cephe": cephe,

                                        "Hesaplanan Işınım (W/m²)": round(bizim_toplam, 2),
                                        "PVGIS (W/m²)": round(pvgis_toplam, 2),
                                        "Fark (W/m²)": round(pvgis_toplam - bizim_toplam, 2),

                                        "Hesaplanan Doğrudan": round(bizim_dogrudan, 2),
                                        "PVGIS Doğrudan": round(float(dusey["poa_direct"]), 2),

                                        "Hesaplanan Yayılı": round(bizim_yayili, 2),
                                        "PVGIS Yayılı": round(float(dusey["poa_sky_diffuse"]), 2),

                                        "Hesaplanan Yansıyan": round(bizim_yansiyan, 2),
                                        "PVGIS Yansıyan": round(float(dusey["poa_ground_diffuse"]), 2)
                                    })

                    karsilastirma_tablosu = pd.DataFrame(
                        karsilastirma_sonuclari
                    )

                    if not karsilastirma_tablosu.empty:
                                                # Zaman bilgisini saat ve gün olarak ayır
                        karsilastirma_tablosu["Zaman"] = pd.to_datetime(
                            karsilastirma_tablosu["Tarih / Saat"], format="%d.%m.%Y %H:%M"
                        )
                        tek_gun = karsilastirma_tablosu["Zaman"].dt.date.nunique() == 1

                        def fark_yuzde(hesaplanan, pvgis):
                            if pvgis > 0:
                                return (hesaplanan - pvgis) / pvgis * 100
                            return None

                        # 1) DÖNEM TOPLAMI - DÖRT CEPHE
                        ozet_satirlari = []

                        for cephe_adi in cephe_yonleri:
                            secili = karsilastirma_tablosu[
                                karsilastirma_tablosu["Cephe"] == cephe_adi
                            ]
                            hesap_kwh = secili["Hesaplanan Işınım (W/m²)"].sum() / 1000
                            pvgis_kwh = secili["PVGIS (W/m²)"].sum() / 1000

                            ozet_satirlari.append({
                                "Cephe": cephe_adi,
                                "Hesaplanan (kWh/m²)": hesap_kwh,
                                "PVGIS (kWh/m²)": pvgis_kwh,
                                "Fark (%)": fark_yuzde(hesap_kwh, pvgis_kwh)
                            })

                        ozet_html = pd.DataFrame(ozet_satirlari).to_html(
                            index=False,
                            float_format=lambda x: f"{x:.2f}",
                            classes="gunes-tablosu",
                            na_rep="—"
                        )

                        st.markdown("#### 📋 Dönem Toplamı: Hesaplanan ve PVGIS")
                        st.markdown(
                            '<div class="tablo-alani">' + ozet_html + '</div>',
                            unsafe_allow_html=True
                        )
                        st.caption(
                            "Fark (%) = (Hesaplanan − PVGIS) / PVGIS × 100. "
                            "Negatif değer, hesabın PVGIS'in altında kaldığını gösterir."
                        )

                        # 2) CEPHE TABLOLARI - 1 gün: saatlik, daha fazlası: günlük
                        cephe_sekmeleri = st.tabs([
                            "🧭 Kuzeydoğu",
                            "☀️ Güneydoğu",
                            "🌤️ Güneybatı",
                            "🧭 Kuzeybatı"
                        ])

                        for sekme, cephe_adi in zip(cephe_sekmeleri, cephe_yonleri):
                            with sekme:
                                secili = karsilastirma_tablosu[
                                    karsilastirma_tablosu["Cephe"] == cephe_adi
                                ]
                                                                # Grafik: Hesaplanan (düz) ve PVGIS (kesikli)
                                isinim_grafik_verisi = secili[[
                                    "Zaman",
                                    "Hesaplanan Işınım (W/m²)",
                                    "PVGIS (W/m²)"
                                ]].melt(id_vars="Zaman", var_name="Kaynak", value_name="Işınım")

                                isinim_grafik_verisi["Kaynak"] = isinim_grafik_verisi["Kaynak"].replace({
                                    "Hesaplanan Işınım (W/m²)": "Hesaplanan",
                                    "PVGIS (W/m²)": "PVGIS"
                                })

                                isinim_kaynaklar = ["Hesaplanan", "PVGIS"]

                                isinim_grafik = (
                                    alt.Chart(isinim_grafik_verisi)
                                    .mark_line()
                                    .encode(
                                        x=alt.X(
                                            "Zaman:T",
                                            title="Tarih / Saat",
                                            axis=alt.Axis(format=eksen_format, labelColor="#FFFFFF",
                                                          tickCount=eksen_tick, labelAngle=0, grid=False)
                                        ),
                                        y=alt.Y(
                                            "Işınım:Q",
                                            title=f"{cephe_adi} Cephe Işınımı (W/m²)",
                                            axis=alt.Axis(labelColor="#FFFFFF")
                                        ),
                                        color=alt.Color(
                                            "Kaynak:N",
                                            scale=alt.Scale(domain=isinim_kaynaklar, range=["#EF4444", "#38BDF8"]),
                                            legend=alt.Legend(title=None, labelColor="#FFFFFF", orient="bottom")
                                        ),
                                        strokeDash=alt.StrokeDash(
                                            "Kaynak:N",
                                            scale=alt.Scale(domain=isinim_kaynaklar, range=[[1, 0], [6, 4]]),
                                            legend=None
                                        ),
                                        size=alt.Size(
                                            "Kaynak:N",
                                            scale=alt.Scale(domain=isinim_kaynaklar, range=[4, 2]),
                                            legend=None
                                        ),
                                        tooltip=[
                                            alt.Tooltip("Zaman:T", title="Tarih", format="%d.%m.%Y %H:%M"),
                                            alt.Tooltip("Kaynak:N", title="Kaynak"),
                                            alt.Tooltip("Işınım:Q", title="Işınım (W/m²)", format=".2f")
                                        ]
                                    )
                                    .properties(
                                        height=400,
                                        background="#1E293B",
                                        padding={"top": 20, "bottom": 10, "left": 10, "right": 10}
                                    )
                                    .configure_view(stroke=None)
                                    .configure_axis(
                                        titleColor="#FFFFFF",
                                        gridColor="#475569",
                                        domainColor="#64748B",
                                        tickColor="#64748B"
                                    )
                                )

                                st.altair_chart(isinim_grafik, use_container_width=True)

                                if tek_gun:
                                    cephe_tablo = pd.DataFrame({
                                        "Saat": secili["Zaman"].dt.strftime("%H:%M"),
                                        "Hesaplanan (W/m²)": secili["Hesaplanan Işınım (W/m²)"],
                                        "PVGIS (W/m²)": secili["PVGIS (W/m²)"],
                                        "Fark (W/m²)": secili["Hesaplanan Işınım (W/m²)"]
                                                       - secili["PVGIS (W/m²)"]
                                    })

                                    toplam_hesap = cephe_tablo["Hesaplanan (W/m²)"].sum()
                                    toplam_pvgis = cephe_tablo["PVGIS (W/m²)"].sum()

                                    toplam_satiri = {
                                        "Saat": "TOPLAM (Wh/m²)",
                                        "Hesaplanan (W/m²)": toplam_hesap,
                                        "PVGIS (W/m²)": toplam_pvgis,
                                        "Fark (W/m²)": toplam_hesap - toplam_pvgis
                                    }
                                else:
                                    cephe_tablo = (
                                        secili.groupby(secili["Zaman"].dt.date)[[
                                            "Hesaplanan Işınım (W/m²)",
                                            "PVGIS (W/m²)"
                                        ]].sum() / 1000
                                    ).reset_index()

                                    cephe_tablo.columns = [
                                        "Gün", "Hesaplanan (kWh/m²)", "PVGIS (kWh/m²)"
                                    ]
                                    cephe_tablo["Gün"] = pd.to_datetime(
                                        cephe_tablo["Gün"]
                                    ).dt.strftime("%d.%m.%Y")
                                    cephe_tablo["Fark (%)"] = [
                                        fark_yuzde(h, p) for h, p in zip(
                                            cephe_tablo["Hesaplanan (kWh/m²)"],
                                            cephe_tablo["PVGIS (kWh/m²)"]
                                        )
                                    ]

                                    toplam_hesap = cephe_tablo["Hesaplanan (kWh/m²)"].sum()
                                    toplam_pvgis = cephe_tablo["PVGIS (kWh/m²)"].sum()

                                    toplam_satiri = {
                                        "Gün": "TOPLAM",
                                        "Hesaplanan (kWh/m²)": toplam_hesap,
                                        "PVGIS (kWh/m²)": toplam_pvgis,
                                        "Fark (%)": fark_yuzde(toplam_hesap, toplam_pvgis)
                                    }

                                cephe_tablo = pd.concat(
                                    [cephe_tablo, pd.DataFrame([toplam_satiri])],
                                    ignore_index=True
                                )

                                cephe_html = cephe_tablo.to_html(
                                    index=False,
                                    float_format=lambda x: f"{x:.2f}",
                                    classes="gunes-tablosu",
                                    na_rep="—"
                                )

                                st.markdown(
                                    '<div class="tablo-alani">' + cephe_html + '</div>',
                                    unsafe_allow_html=True
                                )
                        
                                            # ISINIM BILESENLERI KARSILASTIRMA TABLOSU
                        st.markdown("<div style='height:30px;'></div>", unsafe_allow_html=True)
                        st.markdown(
                            "### ☀️ K Blok Cephelerine Gelen Güneş Işınımı Bileşenleri"
                        )

                        bilesen_sonuclari = []

                        for _, kayit in karsilastirma_tablosu.iterrows():
                            for tur in ["Doğrudan", "Yayılı", "Yansıyan"]:

                                hesaplanan = kayit[f"Hesaplanan {tur}"]
                                pvgis = kayit[f"PVGIS {tur}"]

                                bilesen_sonuclari.append({
                                    "Tarih / Saat": kayit["Tarih / Saat"],
                                    "Cephe": kayit["Cephe"],
                                    "Işınım Türü": tur,
                                    "Hesaplanan (W/m²)": hesaplanan,
                                    "PVGIS (W/m²)": pvgis,
                                    "Fark (W/m²)": round(pvgis - hesaplanan, 2)
                                })

                        bilesen_tablosu = pd.DataFrame(bilesen_sonuclari)

                        bilesen_sekmeleri = st.tabs([
                            "🧭 Kuzeydoğu",
                            "☀️ Güneydoğu",
                            "🌤️ Güneybatı",
                            "🧭 Kuzeybatı"
                        ])
                        for sekme, cephe_adi in zip(
                            bilesen_sekmeleri,
                            ["Kuzeydoğu", "Güneydoğu", "Güneybatı", "Kuzeybatı"]
                        ):
                         with sekme:
                            secili_bilesen_tablo = bilesen_tablosu[
                                bilesen_tablosu["Cephe"] == cephe_adi
                            ][[
                                "Tarih / Saat",
                                "Işınım Türü",
                                "Hesaplanan (W/m²)",
                                "PVGIS (W/m²)",
                                "Fark (W/m²)"
                            ]].copy()

                            bilesen_html = secili_bilesen_tablo.to_html(
                                index=False,
                                float_format=lambda x: f"{x:.2f}",
                                classes="gunes-tablosu"
                            )

                            st.markdown(
                                '<div class="tablo-alani">' + bilesen_html + '</div>',
                                unsafe_allow_html=True
                            )
                    else:
                        st.info("Seçilen tarihler için karşılaştırma verisi yok.")

                except Exception as hata:
                    st.warning(f"Karşılaştırma yapılamadı: {hata}")

                
if "sonuclar" not in locals():
    st.stop()                    
with kademe3:
    st.markdown("### 🌳 K Blok – Gölge Analizi")
    

    bina_verileri = pd.DataFrame([
        ["1. Batıdaki Uzun Bina", 595.53, 111.87, 6.48, 2, 6.00, 40.996039, 29.065656],
        ["2. Kırmızı Çatılı Bina", 798.17, 119.82, 43.28, 3, 9.00, 40.996331, 29.065183],
        ["3. L Biçimli Bina", 885.72, 168.33, 40.67, 2, 6.00, 40.996669, 29.065506],
        ["4. Büyük Avlulu Bina", 1909.01, 235.77, 96.82, 2, 8.00, 40.996775, 29.064589],
        ["5. Yeşil Çatılı Bina", 179.56, 54.81, 14.15, 1, 4.00, 40.996267, 29.066203],
    ], columns=[
        "Bina",
        "Çatı Alanı (m²)",
        "Çevre (m)",
        "K Blok'a Uzaklık (m)",
        "Kat Sayısı",
        "Tahmini Yükseklik (m)",
        "Enlem",
        "Boylam"
    ])

    # Komşu binaların köşe koordinatlarını ve yüksekliklerini eşleştir
    komsu_kml_adlari = [
        "komşu-1",
        "komşu 2 kırmızı çatılı bina",
        "komşu 3 l şeklinde bina",
        "komşu 4 uzak büyük bina",
        "K blok arkası 2 katlı bina"
    ]

    komsu_geometrileri = {}

    for i, kml_adi in enumerate(komsu_kml_adlari):
        komsu_geometrileri[bina_verileri.iloc[i]["Bina"]] = {
            "poligon": next(poligon for ad, poligon in bina_poligonlari.items() if ad.startswith(kml_adi[:7])),
            "yukseklik": bina_verileri.iloc[i]["Tahmini Yükseklik (m)"]
        }

    # K Blok'un dört çatı bölümünün gerçek sınırları
    kblok_cati_poligonlari = {
        "Ana Çatı": bina_poligonlari["ana çatı  üst"],
        "Arka Çıkıntı 18m": cati_18m_panel_alani,
        "Arka Çıkıntı 21m": cati_21m_bakim_alani,
        "Ön Alçak Kademe 1": bina_poligonlari["1 düşü ön taraf"],
        "Ön Alçak Kademe 2": bina_poligonlari["2 düşü ön taraf"]
    }

    # K Blok çatı bölümlerinin mevcut yükseklikleri
    
    kblok_cati_yukseklikleri = {
        "Ana Çatı": 15.0,
        "Arka Çıkıntı 18m": 18.0,
        "Arka Çıkıntı 21m": 21.0,
        "Ön Alçak Kademe 1": 6.0,
        "Ön Alçak Kademe 2": 3.0
    }
        # K Blok cephe analizi için çatı sınırlarının kenarları
    kblok_cephe_kenarlari = []

    for bolum_adi, poligon in kblok_cati_poligonlari.items():
        koordinatlar = list(poligon.exterior.coords)

        for i in range(len(koordinatlar) - 1):
            baslangic = koordinatlar[i]
            bitis = koordinatlar[i + 1]

            kblok_cephe_kenarlari.append({
                "bolum": bolum_adi,
                "baslangic": baslangic,
                "bitis": bitis
            })
                # K Blok kenarlarının uzunluk ve doğrultuları
    for sira, kenar in enumerate(kblok_cephe_kenarlari, start=1):
        x1, y1 = kenar["baslangic"]
        x2, y2 = kenar["bitis"]

        dx = x2 - x1
        dy = y2 - y1

        uzunluk = math.hypot(dx, dy)
        dogrultu = math.degrees(math.atan2(dx, dy)) % 360
        poligon = kblok_cati_poligonlari[kenar["bolum"]]

        dis_azimut = (
            dogrultu + (90 if poligon.exterior.is_ccw else -90)
        ) % 360
        kenar["uzunluk"] = uzunluk
        kenar["dis_azimut"] = dis_azimut

        kenar["cephe_yonu"] = min(
        cephe_yonleri,
        key=lambda yon: abs(
            (dis_azimut - cephe_yonleri[yon] + 180) % 360 - 180
        )
    )
            # Kenarları dört cephe yönüne göre gruplandır
    cephe_kenar_gruplari = {
        yon: [] for yon in cephe_yonleri
    }

    for kenar in kblok_cephe_kenarlari:
        cephe_kenar_gruplari[kenar["cephe_yonu"]].append(kenar)
        # Diğer çatı bölümlerine yakın kenarları belirle
    from shapely.geometry import LineString
        # Ön kademeli cephelerin dikey yükseklik aralıkları
    on_cephe_yukseklik_araliklari = {
        # Ana çatı (15 m)
        2: (0.0, 15.0),    # KB dış cephe
        3: (6.0, 15.0),    # GB, Ön Kademe 1'in üstündeki cam cephe
        4: (0.0, 15.0),    # GD dış cephe
        5: (0.0, 15.0),    # KD dış cephe
        # Arka çıkıntı 18 m
        8: (0.0, 18.0),    # KB dış cephe
        9: (15.0, 18.0),   # Ana çatıdan yükselen duvar
        10: (15.0, 18.0),  # Ana çatıdan yükselen duvar
        11: (0.0, 18.0),   # KD dış cephe
        # Kule 21 m
        13: (18.0, 21.0),  # 18 m çatıdan yükselen duvar
        14: (18.0, 21.0),  # 18 m çatıdan yükselen duvar
        15: (0.0, 21.0),   # KD dış cephe
        16: (0.0, 21.0),   # KB dış cephe
        # Ön kademe 1 (6 m)
        17: (3.0, 6.0),    # GB, Ön Kademe 2'nin üstü
        18: (0.0, 6.0),    # GD
        20: (0.0, 6.0),    # KB
        # Ön kademe 2 (3 m)
        21: (0.0, 3.0),    # KB
        22: (0.0, 3.0),    # GB ön cephe
        23: (0.0, 3.0)     # GD
    }

        # Ön cephe için dikey yüzey adaylarını oluştur
    on_cephe_yuzeyleri = []

    for kenar_no, (alt_h, ust_h) in on_cephe_yukseklik_araliklari.items():
        kenar = kblok_cephe_kenarlari[kenar_no - 1]

        on_cephe_yuzeyleri.append({
            "kenar_no": kenar_no,
            "baslangic": kenar["baslangic"],
            "bitis": kenar["bitis"],
            "alt_yukseklik": alt_h,
            "ust_yukseklik": ust_h,
            "alan": kenar["uzunluk"] * (ust_h - alt_h)
        })

            # Cephedeki bir noktanın komşu bina gölgesinde kalıp kalmadığını kontrol et
    def cephe_noktasi_golgede_mi(x, y, z, gunes_yuksekligi, gunes_azimutu):
        if gunes_yuksekligi <= 0:
            return False

        gunes_yonu = math.radians((gunes_azimutu + 180) % 360)
        uzaklik = 1000.0

        isin = LineString([
            (x, y),
            (
                x + uzaklik * math.sin(gunes_yonu),
                y + uzaklik * math.cos(gunes_yonu)
            )
        ])

        for bilgi in komsu_geometrileri.values():
            kesisim = isin.intersection(bilgi["poligon"])

            if kesisim.is_empty:
                continue

            mesafe = kesisim.distance(Point(x, y))
            isin_yuksekligi = z + mesafe * math.tan(
                math.radians(gunes_yuksekligi)
            )

            if isin_yuksekligi < bilgi["yukseklik"]:
                return True

        return False
    # Ön cephe yüzeylerinde gölge kontrol noktaları
    for yuzey in on_cephe_yuzeyleri:
        x1, y1 = yuzey["baslangic"]
        x2, y2 = yuzey["bitis"]

        # Noktalar duvardan 5 cm dışarı alınır (duvarın kendi binası engel sayılmasın)
        dis_yon = math.radians(
            kblok_cephe_kenarlari[yuzey["kenar_no"] - 1]["dis_azimut"]
        )
        dx_dis, dy_dis = math.sin(dis_yon), math.cos(dis_yon)

        noktalar = []

        for i in range(5):
            t = (i + 0.5) / 5

            for j in range(5):
                z = yuzey["alt_yukseklik"] + (
                    (j + 0.5) / 5
                ) * (
                    yuzey["ust_yukseklik"] - yuzey["alt_yukseklik"]
                )

                noktalar.append((
                    x1 + t * (x2 - x1) + 0.05 * dx_dis,
                    y1 + t * (y2 - y1) + 0.05 * dy_dis,
                    z
                ))

        yuzey["kontrol_noktalari"] = noktalar
          
    # 3. Kademe - Saatlik ön cephe gölge analizi
    saatlik_golge_sonuclari = []
    for veri in sonuclar:
     gunes_yuksekligi = veri["Güneş Yüksekliği (α)"]

     if gunes_yuksekligi <= 0:
        continue

     gunes_azimutu = veri["Güneş Azimut Açısı (γs)"]
     for yuzey in on_cephe_yuzeyleri:

        kenar = kblok_cephe_kenarlari[yuzey["kenar_no"] - 1]
        gunes_yonu = (gunes_azimutu + 180) % 360
        cephe_yonu = kenar["dis_azimut"]

        aci_farki = (gunes_yonu - cephe_yonu + 180) % 360 - 180
        gunes_aliyor_mu = abs(aci_farki) < 90

        noktalar = yuzey["kontrol_noktalari"]
        toplam_nokta = len(noktalar)
        if toplam_nokta == 0:
            continue
        golgeli_nokta = sum(
            cephe_noktasi_golgede_mi(
                x, y, z,
                gunes_yuksekligi,
                gunes_azimutu
            )
            for x, y, z in noktalar
        )
        golge_orani = 100 * golgeli_nokta / toplam_nokta
        saatlik_golge_sonuclari.append({
            "Tarih": str(veri["Tarih"]),
            "Saat": veri["Saat (Türkiye)"],
            "Kenar No": yuzey["kenar_no"],
            "Cephe Yönü": kblok_cephe_kenarlari[yuzey["kenar_no"] - 1]["cephe_yonu"],
            "Toplam Nokta": toplam_nokta,
            "Gölgeli Nokta": golgeli_nokta,
            "Gölge Oranı (%)": round(golge_orani, 2),
            "Doğrudan Güneş Alıyor mu?": "Evet" if gunes_aliyor_mu else "Hayır"

        })
    saatlik_golge_df = pd.DataFrame(saatlik_golge_sonuclari)

    with st.expander("📋 Ham veri: Saatlik ön cephe gölge analizi (açmak için tıklayın)"):
        st.dataframe(saatlik_golge_df, use_container_width=True, hide_index=True)
    
    if "karsilastirma_tablosu" in locals() and not karsilastirma_tablosu.empty:
        st.subheader("3.3 - Komşu Binaların Cephe Güneş Kazancına Etkisi (Gölgeli / Gölgesiz)")
        st.caption("Bu tablo yalnızca komşu bina gölgesini içerir. K Blok'un kendi gölgesiyle birleşik sonuçlar 'Detaylı Gölge ve Enerji Kaybı' sekmesindedir.")
        golge_eslestirme = saatlik_golge_df.copy()

        golge_eslestirme["Tarih / Saat"] = pd.to_datetime(
            golge_eslestirme["Tarih"] + " " + golge_eslestirme["Saat"]
        ).dt.strftime("%d.%m.%Y %H:%M")
        karsilastirma_tablosu["Tarih / Saat"] = pd.to_datetime(
            karsilastirma_tablosu["Tarih / Saat"],
            format="%d.%m.%Y %H:%M"
        ).dt.strftime("%d.%m.%Y %H:00")
        birlesik_tablo = golge_eslestirme.merge(
            karsilastirma_tablosu,
            left_on=["Tarih / Saat", "Cephe Yönü"],
            right_on=["Tarih / Saat", "Cephe"],
            how="left"
        )
        birlesik_tablo["Gölgesiz Işınım (W/m²)"] = (
            birlesik_tablo["Hesaplanan Doğrudan"]
            + birlesik_tablo["Hesaplanan Yayılı"]
            + birlesik_tablo["Hesaplanan Yansıyan"]
        )

        birlesik_tablo["Gölgeli Işınım (W/m²)"] = (
            birlesik_tablo["Hesaplanan Doğrudan"]
            * (1 - birlesik_tablo["Gölge Oranı (%)"] / 100)
            + birlesik_tablo["Hesaplanan Yayılı"]
            + birlesik_tablo["Hesaplanan Yansıyan"]
        )
        birlesik_tablo["Kayıp (%)"] = (
            (
                birlesik_tablo["Gölgesiz Işınım (W/m²)"]
                - birlesik_tablo["Gölgeli Işınım (W/m²)"]
            )
            / birlesik_tablo["Gölgesiz Işınım (W/m²)"].replace(0, float("nan"))
            * 100
        ).fillna(0).round(2)
                # Kayıp oranı kenar alanına göre ağırlıklı hesaplanır
        kenar_alanlari = {
            yuzey["kenar_no"]: yuzey["alan"] for yuzey in on_cephe_yuzeyleri
        }
        birlesik_tablo["Alan (m²)"] = birlesik_tablo["Kenar No"].map(kenar_alanlari)

        birlesik_tablo["Gölgesiz × Alan"] = (
            birlesik_tablo["Gölgesiz Işınım (W/m²)"] * birlesik_tablo["Alan (m²)"]
        )
        birlesik_tablo["Gölgeli × Alan"] = (
            birlesik_tablo["Gölgeli Işınım (W/m²)"] * birlesik_tablo["Alan (m²)"]
        )

        alan_toplamlari = birlesik_tablo.groupby("Cephe Yönü", as_index=False)[
            ["Gölgesiz × Alan", "Gölgeli × Alan", "Alan (m²)"]
        ].sum()

        ozet_tablo = pd.DataFrame({
            "Cephe Yönü": alan_toplamlari["Cephe Yönü"],
            "Gölgesiz Işınım (W/m²)": (
                alan_toplamlari["Gölgesiz × Alan"] / alan_toplamlari["Alan (m²)"]
            ),
            "Gölgeli Işınım (W/m²)": (
                alan_toplamlari["Gölgeli × Alan"] / alan_toplamlari["Alan (m²)"]
            )
        })

        ozet_tablo["Kayıp (%)"] = (
            100
            * (
                ozet_tablo["Gölgesiz Işınım (W/m²)"]
                - ozet_tablo["Gölgeli Işınım (W/m²)"]
            )
            / ozet_tablo["Gölgesiz Işınım (W/m²)"].replace(0, float("nan"))
        ).fillna(0).round(2)

        enerji_tablo = ozet_tablo[
            ["Cephe Yönü", "Gölgesiz Işınım (W/m²)", "Gölgeli Işınım (W/m²)"]
        ].copy()

        enerji_tablo["Gölgesiz Enerji (kWh/m²)"] = (
            enerji_tablo["Gölgesiz Işınım (W/m²)"]
            * birlesik_tablo["Tarih / Saat"].nunique()
            / 1000
        )

        enerji_tablo["Gölgeli Enerji (kWh/m²)"] = (
            enerji_tablo["Gölgeli Işınım (W/m²)"]
            * birlesik_tablo["Tarih / Saat"].nunique()
            / 1000
        )
        enerji_tablo["Kayıp (%)"] = ozet_tablo["Kayıp (%)"]


        st.dataframe(
            enerji_tablo[
                ["Cephe Yönü", "Gölgesiz Enerji (kWh/m²)",
                "Gölgeli Enerji (kWh/m²)", "Kayıp (%)"]
            ].round(2),
            hide_index=True,
            use_container_width=True
        )

    # Komşu binaların metre cinsinden koordinatları
    bina_verileri[["X (m)", "Y (m)"]] = bina_verileri.apply(
        lambda satir: pd.Series(
            koordinat_metreye(
                satir["Enlem"],
                satir["Boylam"]
            )
        ),
        axis=1
    )

    # Binaların K Blok'a göre konum hesaplamaları
    import math

    k_blok_enlem = 40.995997
    k_blok_boylam = 29.065936

    def bina_konumu_hesapla(enlem, boylam):
        lat1 = math.radians(k_blok_enlem)
        lon1 = math.radians(k_blok_boylam)
        lat2 = math.radians(enlem)
        lon2 = math.radians(boylam)

        dlat = lat2 - lat1
        dlon = lon2 - lon1

        a = (
            math.sin(dlat / 2) ** 2
            + math.cos(lat1) * math.cos(lat2)
            * math.sin(dlon / 2) ** 2
        )

        mesafe = 2 * 6371000 * math.asin(
            min(1.0, math.sqrt(a))
        )

        x = math.sin(dlon) * math.cos(lat2)
        y = (
            math.cos(lat1) * math.sin(lat2)
            - math.sin(lat1) * math.cos(lat2) * math.cos(dlon)
        )

        azimut = (
            math.degrees(math.atan2(x, y)) + 360
        ) % 360

        return round(mesafe, 2), round(azimut, 2)

    konum_sonuclari = bina_verileri.copy()

    konum_sonuclari[
        ["Merkezler Arası Mesafe (m)", "Konum Azimutu (°)"]
    ] = konum_sonuclari.apply(
        lambda satir: pd.Series(
            bina_konumu_hesapla(
                satir["Enlem"],
                satir["Boylam"]
            )
        ),
        axis=1
    )

    def yon_belirle(azimut):
        yonler = [
            "Kuzey", "Kuzeydoğu", "Doğu", "Güneydoğu",
            "Güney", "Güneybatı", "Batı", "Kuzeybatı"
        ]
        indeks = int((azimut + 22.5) // 45) % 8
        return yonler[indeks]

    konum_sonuclari["Yön"] = konum_sonuclari[
        "Konum Azimutu (°)"
    ].apply(yon_belirle)

    st.markdown("#### 🏢 K Blok ve Çevre Binalarının Verileri")

    bina_tablosu = konum_sonuclari[[
        "Bina",
        "Kat Sayısı",
        "Tahmini Yükseklik (m)",
        "Çatı Alanı (m²)",
        "K Blok'a Uzaklık (m)",
        "Merkezler Arası Mesafe (m)",
        "Yön"
    ]].rename(columns={
        "Tahmini Yükseklik (m)": "Yükseklik (m)",
        "K Blok'a Uzaklık (m)": "En Yakın Mesafe (m)"
    })

    st.dataframe(bina_tablosu, hide_index=True, use_container_width=True)
    st.caption(
        "En yakın mesafe: iki binanın birbirine en yakın duvarları arası. "
        "Merkezler arası mesafe: bina merkezleri arası. "
        "Yükseklik: kat sayısı × 3 m (+ çatı payı)."
    )
   
             
    if "sonuclar" in locals() and sonuclar:
        st.markdown("#### 🌤️ Saatlik Gölge Uzunluğu ve Yönü")

        golge_sonuclari = []

        for veri in sonuclar:
            yukseklik_acisi = veri["Güneş Yüksekliği (α)"]
            gunes_azimutu = veri["Güneş Azimut Açısı (γs)"]

            if yukseklik_acisi <= 0 or gunes_azimutu is None:
                continue

            golge_azimutu = gunes_azimutu % 360

            for _, bina in bina_verileri.iterrows():
                golge_uzunlugu = bina["Tahmini Yükseklik (m)"] / math.tan(
                    math.radians(yukseklik_acisi)
                )

                golge_bitis_x = (
                    bina["X (m)"]
                    + golge_uzunlugu * math.sin(math.radians(golge_azimutu))
                )

                golge_bitis_y = (
                    bina["Y (m)"]
                    + golge_uzunlugu * math.cos(math.radians(golge_azimutu))
                )

                golge_sonuclari.append({
                    "Tarih": veri["Tarih"],
                    "Saat": veri["Saat (Türkiye)"],
                    "Bina": bina["Bina"],
                    "Gölge Uzunluğu (m)": round(golge_uzunlugu, 2),
                    "Gölge Azimutu (°)": round(golge_azimutu, 2),
                    "Gölge Yönü": yon_belirle(golge_azimutu),
                    "Gölge Bitiş X (m)": round(golge_bitis_x, 2),
                    "Gölge Bitiş Y (m)": round(golge_bitis_y, 2)
                })


        st.dataframe(
            pd.DataFrame(golge_sonuclari),
            hide_index=True,
            use_container_width=True
        )
        
        # Komşu binaların saatlik zemin gölge izdüşümleri
        geometrik_golge_sonuclari = []

        for veri in sonuclar:
            yukseklik = veri["Güneş Yüksekliği (α)"]
            azimut = veri["Güneş Azimut Açısı (γs)"]

            if yukseklik <= 0 or azimut is None:
                continue

            golge_yonu = azimut % 360

            for bina_adi, bilgi in komsu_geometrileri.items():
                golge = golge_alani_hesapla(
                    bilgi["poligon"],
                    bilgi["yukseklik"],
                    yukseklik,
                    golge_yonu
                )

                geometrik_golge_sonuclari.append({
                    "Tarih": veri["Tarih"],
                    "Saat": veri["Saat (Türkiye)"],
                    "Bina": bina_adi,
                    "Gölge İzdüşümü (m²)": round(golge.difference(bilgi["poligon"]).area, 2)
                })

        st.markdown("#### Geometrik Zemin Gölge İzdüşümleri")
        st.dataframe(
            pd.DataFrame(geometrik_golge_sonuclari),
            hide_index=True,
            use_container_width=True
        )

        # K Blok çatı bölümlerine düşen saatlik komşu bina gölgeleri
        cati_golge_sonuclari = []

        for veri in sonuclar:
            gunes_yuksekligi = veri["Güneş Yüksekliği (α)"]
            gunes_azimutu = veri["Güneş Azimut Açısı (γs)"]

            if gunes_yuksekligi <= 0 or gunes_azimutu is None:
                continue

            golge_yonu = gunes_azimutu % 360

            for cati_adi, cati_poligonu in kblok_cati_poligonlari.items():
                cati_yuksekligi = kblok_cati_yukseklikleri[cati_adi]

                golgeler = []

                for bilgi in komsu_geometrileri.values():
                    golge = golge_alani_hesapla(
                        bilgi["poligon"],
                        bilgi["yukseklik"],
                        gunes_yuksekligi,
                        golge_yonu,
                        alici_yuksekligi=cati_yuksekligi
                    )

                    if not golge.is_empty:
                        golgeler.append(golge)

                toplam_golge = (
                    unary_union(golgeler) if golgeler else Polygon()
                )

                golgelenen_alan = cati_poligonu.intersection(
                    toplam_golge
                ).area

                # Gölge ile çatı arasındaki en kısa mesafe
                golge_mesafesi = (
                    round(cati_poligonu.distance(toplam_golge), 2)
                    if not toplam_golge.is_empty
                    else None
                )


                cati_golge_sonuclari.append({
                    "Tarih": veri["Tarih"],
                    "Saat": veri["Saat (Türkiye)"],
                    "Çatı Bölümü": cati_adi,
                    "Gölgelenen Alan (m²)": round(golgelenen_alan, 2),
                    "Gölgeye En Yakın Mesafe (m)": golge_mesafesi
                })

        with st.expander("📋 Ham veri: K Blok çatısına düşen komşu gölgesi (açmak için tıklayın)"):
            st.dataframe(
                pd.DataFrame(cati_golge_sonuclari).fillna("—"),
                hide_index=True,
                use_container_width=True
            )

        # K Blok ve komşu binaların geometrik yerleşimi
        st.markdown("#### K Blok ve Komşu Binaların Yerleşimi")

        fig_binalar = go.Figure()

         # Eski tek parça arka çıkıntı yerine 18 m ve 21 m ayrı çizilir
        cizim_poligonlari = {
            ad: p for ad, p in bina_poligonlari.items()
            if not ad.startswith("arka plan")
        }
        cizim_poligonlari["K Blok - 18 m"] = cati_18m_panel_alani
        cizim_poligonlari["K Blok - 21 m"] = cati_21m_bakim_alani

        for bina_adi, poligon in cizim_poligonlari.items():
            x, y = poligon.exterior.xy

            fig_binalar.add_trace(go.Scatter(
                x=list(x),
                y=list(y),
                mode="lines",
                fill="toself",
                name=bina_adi
            ))
        fig_binalar.update_layout(
            xaxis_title="Doğu - Batı (m)",
            yaxis_title="Kuzey - Güney (m)",
            yaxis=dict(scaleanchor="x", scaleratio=1),
            height=650
        )

        # Saatlik gölge görüntüleme seçimi

        secili_tarih = st.selectbox(
            "Gölge görüntüleme tarihi",
            sorted(set(v["Tarih"] for v in sonuclar)),
            key="kblok_golge_tarihi"
        )

        secili_saat = st.selectbox(
            "Gölge görüntüleme saati",
            sorted(set(str(v["Saat (Türkiye)"]) for v in sonuclar)),
            index=3,
            key="kblok_golge_saati_harita_tek"
        )
        
        ornek_veri = next(
            (
                v for v in sonuclar
                if v["Tarih"] == secili_tarih
                and str(v["Saat (Türkiye)"]) == secili_saat
            ),
            None
        )

        if ornek_veri is not None:
            ornek_yukseklik = ornek_veri["Güneş Yüksekliği (α)"]
            ornek_azimut = ornek_veri["Güneş Azimut Açısı (γs)"]

            if ornek_yukseklik > 0 and ornek_azimut is not None:
                for bina_adi, bilgi in komsu_geometrileri.items():
                    golge = golge_alani_hesapla(
                        bilgi["poligon"],
                        bilgi["yukseklik"],
                        ornek_yukseklik,
                        ornek_azimut % 360
                    )

                    # Bina tabanını gölge çiziminden ayır
                    golge = golge.difference(bilgi["poligon"])

                    if golge.is_empty:
                        continue

                    parcalar = (
                        [golge] if golge.geom_type == "Polygon"
                        else list(golge.geoms)
                    )

                    for parca in parcalar:
                        x, y = parca.exterior.xy

                        fig_binalar.add_trace(go.Scatter(
                            x=list(x),
                            y=list(y),
                            mode="lines",
                            fill="toself",
                            fillcolor="rgba(70,70,70,0.35)",
                            line=dict(color="rgba(70,70,70,0.5)"),
                            name="Gölge - " + bina_adi,
                            showlegend=False
                        ))

                # K Blok'un kendi gölgesi (5 çatı bölümü, mavi)
                kblok_golge = unary_union([
                    golge_alani_hesapla(
                        kblok_cati_poligonlari[ad],
                        kblok_cati_yukseklikleri[ad],
                        ornek_yukseklik,
                        ornek_azimut % 360
                    )
                    for ad in kblok_cati_poligonlari
                ]).difference(
                    unary_union(list(kblok_cati_poligonlari.values()))
                )

                if not kblok_golge.is_empty:
                    parcalar = (
                        [kblok_golge] if kblok_golge.geom_type == "Polygon"
                        else [g for g in kblok_golge.geoms if g.geom_type == "Polygon"]
                    )

                    for parca in parcalar:
                        x, y = parca.exterior.xy
                        fig_binalar.add_trace(go.Scatter(
                            x=list(x),
                            y=list(y),
                            mode="lines",
                            fill="toself",
                            fillcolor="rgba(30,64,175,0.35)",
                            line=dict(color="rgba(30,64,175,0.6)"),
                            name="Gölge - K Blok",
                            showlegend=False
                        ))
        st.plotly_chart(fig_binalar, use_container_width=True)
                # K Blok kenar numaraları - yalnızca K Blok, net görünüm
        st.markdown("#### K Blok Kenar Numaraları")
        fig_kenar = go.Figure()
        kenar_renkleri = {
            "Ana Çatı": "#F59E0B",
            "Arka Çıkıntı 18m": "#10B981",
            "Arka Çıkıntı 21m": "#EF4444",
            "Ön Alçak Kademe 1": "#3B82F6",
            "Ön Alçak Kademe 2": "#A855F7",
        }
        for ad, poligon in kblok_cati_poligonlari.items():
            px, py = poligon.exterior.xy
            fig_kenar.add_trace(go.Scatter(
                x=list(px), y=list(py), mode="lines", fill="toself",
                name=f"{ad} ({kblok_cati_yukseklikleri[ad]:.0f} m)",
                line=dict(color=kenar_renkleri[ad], width=2), opacity=0.5
            ))
        for sira, kenar in enumerate(kblok_cephe_kenarlari, start=1):
            x1, y1 = kenar["baslangic"]
            x2, y2 = kenar["bitis"]
            yon = math.radians(kenar["dis_azimut"])
            fig_kenar.add_annotation(
                x=(x1 + x2) / 2 - 1.0 * math.sin(yon),
                y=(y1 + y2) / 2 - 1.0 * math.cos(yon),
                text=str(sira), showarrow=False,
                font=dict(size=13, color="black"), bgcolor="white",
                bordercolor=kenar_renkleri[kenar["bolum"]], borderwidth=1
            )
        fig_kenar.update_layout(
            xaxis_title="Doğu - Batı (m)", yaxis_title="Kuzey - Güney (m)",
            yaxis=dict(scaleanchor="x", scaleratio=1),
            height=750, plot_bgcolor="white"
        )
        st.plotly_chart(fig_kenar, use_container_width=True)

        st.subheader("Dört Mevsim İçin Saatlik Gölge Görselleri")
        # Saatlik görseller için gölgesiz temel bina haritası
        fig_temel = go.Figure(
                data=[
                    iz for iz in fig_binalar.data
                    if not str(iz.name).startswith("Gölge - ")
                ],
                layout=fig_binalar.layout
            )
        fig_temel.layout.annotations = []
        # Dört mevsim için örnek günler
        mevsim_tarihleri = {
                "İlkbahar": "2023-03-21",
                "Yaz": "2023-06-21",
                "Sonbahar": "2023-09-23",
                "Kış": "2023-12-21"
            }
        mevsim_sekmeleri = st.tabs(list(mevsim_tarihleri.keys()))

        for sekme, (mevsim, tarih) in zip(
                mevsim_sekmeleri, mevsim_tarihleri.items()
            ):
                with sekme:
                    st.write(f"{mevsim} – {tarih}")
                    gun_mevsim = pd.Timestamp(tarih).date()
                    delta_mevsim = deklinasyon_hesapla(gun_mevsim)

                    saatlik_gunes = []

                    for saat_mevsim in range(24):
                        gunes_saati = gunes_zamani_hesapla(
                        gun_mevsim, saat_mevsim, boylam
                        )
                        omega = saat_acisi_hesapla(gunes_saati)
                        zenit = zenit_acisi_hesapla(enlem, delta_mevsim, omega)
                        alfa = gunes_yuksekligi_hesapla(zenit)
                        azimut = gunes_azimutu_hesapla(
                        enlem, delta_mevsim, omega, zenit
                        )

                        if alfa > 0 and azimut is not None:
                            saatlik_gunes.append({
                            "Saat": f"{saat_mevsim:02d}:00",
                            "Yükseklik": alfa,
                            "Azimut": azimut
                        })

                    st.write(f"Gündüz saatleri: {len(saatlik_gunes)}")
                            
                    # İlk gündüz saati için gölge görseli
                    if saatlik_gunes:
                        sutunlar = st.columns(3)
                        for i, veri in enumerate(saatlik_gunes):
                            fig_saatlik = go.Figure(fig_temel)

                            for bina_adi, bilgi in komsu_geometrileri.items():
                                golge = golge_alani_hesapla(
                                    bilgi["poligon"],
                                    bilgi["yukseklik"],
                                    veri["Yükseklik"],
                                    veri["Azimut"] % 360
                                )

                                golge = golge.difference(bilgi["poligon"])

                                if golge.is_empty:
                                    continue

                                parcalar = (
                                    [golge] if golge.geom_type == "Polygon"
                                    else list(golge.geoms)
                                )

                                for parca in parcalar:
                                    x, y = parca.exterior.xy
                                    fig_saatlik.add_trace(go.Scatter(
                                        x=list(x),
                                        y=list(y),
                                        mode="lines",
                                        fill="toself",
                                        fillcolor="rgba(70,70,70,0.35)",
                                        line=dict(color="rgba(70,70,70,0.5)"),
                                        name="Gölge - " + bina_adi,
                                        showlegend=False
                                    ))
                             # K Blok'un kendi gölgesi (5 çatı bölümü, mavi)
                            kblok_golgeleri = [
                                golge_alani_hesapla(
                                    kblok_cati_poligonlari[ad],
                                    kblok_cati_yukseklikleri[ad],
                                    veri["Yükseklik"],
                                    veri["Azimut"] % 360
                                )
                                for ad in kblok_cati_poligonlari
                            ]

                            kblok_golge = unary_union(kblok_golgeleri).difference(
                                unary_union(list(kblok_cati_poligonlari.values()))
                            )

                            if not kblok_golge.is_empty:
                                parcalar = (
                                    [kblok_golge] if kblok_golge.geom_type == "Polygon"
                                    else [g for g in kblok_golge.geoms if g.geom_type == "Polygon"]
                                )

                                for parca in parcalar:
                                    x, y = parca.exterior.xy
                                    fig_saatlik.add_trace(go.Scatter(
                                        x=list(x),
                                        y=list(y),
                                        mode="lines",
                                        fill="toself",
                                        fillcolor="rgba(30,64,175,0.35)",
                                        line=dict(color="rgba(30,64,175,0.6)"),
                                        name="Gölge - K Blok",
                                        showlegend=False
                                    ))

                            fig_saatlik.update_layout(
                                height=260,
                                margin=dict(l=5, r=5, t=5, b=5),
                                showlegend=False
                            )

                            with sutunlar[i % 3]:
                                st.write(f"Saat: {veri['Saat']}")
                                st.plotly_chart(
                                    fig_saatlik,
                                    use_container_width=True,
                                    key=f"golge_{mevsim}_{i}"
                                )

# 3. Kademe - Detaylı gölge ve enerji kaybı analizi
with golge_detay:
    st.header("K Blok - Detaylı Gölge ve Enerji Kaybı Analizi")
    st.info("Saatlik gölge alanları, gölge oranları ve enerji kayıpları burada hesaplanacak.")

    st.subheader("KML Geometri Kontrolü")

    geometri_kontrol = pd.DataFrame([
        {
            "KML Poligon Adı": ad,
            "Alan (m²)": round(poligon.area, 2)
        }
        for ad, poligon in bina_poligonlari.items()
    ])

    st.dataframe(
        geometri_kontrol,
        hide_index=True,
        use_container_width=True
    )

    # K Blok - Kendi gölgesini oluşturan bölümler
    kendi_golge_engelleri = {
        "Ana Çatı": {
            "poligon": kblok_cati_poligonlari["Ana Çatı"],
            "yukseklik": 15.0
        },
        "Arka Çıkıntı 18m": {
                "poligon": kblok_cati_poligonlari["Arka Çıkıntı 18m"],
                "yukseklik": 18.0
            },
        "Arka Çıkıntı 21m": {
                "poligon": kblok_cati_poligonlari["Arka Çıkıntı 21m"],
                "yukseklik": 21.0
        },

        "Ön Alçak Kademe 1": {
            "poligon": kblok_cati_poligonlari["Ön Alçak Kademe 1"],
            "yukseklik": 6.0
        },
        "Ön Alçak Kademe 2": {
            "poligon": kblok_cati_poligonlari["Ön Alçak Kademe 2"],
            "yukseklik": 3.0
        }
    }

    # Cephe noktasının bir bina tarafından gölgelenme kontrolü
    def nokta_golgede_mi(x, y, z, gunes_yuksekligi,
                         gunes_azimutu, engeller):

        if gunes_yuksekligi <= 0:
            return False

        # Güney referanslı azimutu kuzey referansına dönüştür
        yon = math.radians((gunes_azimutu + 180) % 360)

        baslangic = Point(x, y)
        uzaklik = 1000.0

        isin = LineString([
            (x, y),
            (
                x + uzaklik * math.sin(yon),
                y + uzaklik * math.cos(yon)
            )
        ])

        for bilgi in engeller.values():
            poligon = bilgi["poligon"]
            yukseklik = bilgi["yukseklik"]

            # Noktanın üzerinde bulunduğu bina bölümünü atla
            if poligon.buffer(0.01).covers(baslangic) and yukseklik <= z:

                continue

            kesisim = isin.intersection(poligon)

            if kesisim.is_empty:
                continue

            mesafe = baslangic.distance(kesisim)

            isin_yuksekligi = (
                z + mesafe * math.tan(
                    math.radians(gunes_yuksekligi)
                )
            )

            if isin_yuksekligi < yukseklik:
                return True

        return False
    
    # Detaylı gölge analizi - Cephe alanı kontrolü
    cephe_alan_kontrol = []

    for yuzey in on_cephe_yuzeyleri:
        kenar_no = yuzey["kenar_no"]
        cephe = kblok_cephe_kenarlari[kenar_no - 1]["cephe_yonu"]

        cephe_alan_kontrol.append({
            "Cephe": cephe,
            "Kenar No": kenar_no,
            "Yüzey Alanı (m²)": round(yuzey["alan"], 2)
        })

    st.subheader("Gölge Analizine Dahil Edilen Cepheler")
    st.dataframe(
        pd.DataFrame(cephe_alan_kontrol),
        hide_index=True,
        use_container_width=True
    )

    # 48. Adım - Mevsim seçimi
    st.markdown("### ☀️ Mevsimsel Cephe Enerji Analizi")
        # Mevsim butonları - geniş ve eşit aralıklı
    st.markdown("""
    <style>
    .st-key-enerji_mevsim_secimi {
        width: 100% !important;
    }

    .st-key-enerji_mevsim_secimi [data-testid="stSegmentedControl"] {
        width: 100% !important;
    }

    .st-key-enerji_mevsim_secimi [data-baseweb="button-group"],
    .st-key-enerji_mevsim_secimi [role="radiogroup"] {
        display: flex !important;
        width: 100% !important;
        gap: 12px !important;
    }

    .st-key-enerji_mevsim_secimi [role="radio"] {
        flex: 1 1 0 !important;
        min-width: 140px !important;
        min-height: 55px !important;
        background: #17365D !important;
        border: 2px solid #4678A8 !important;
        border-radius: 8px !important;
        color: white !important;
        font-weight: 700 !important;
    }

    .st-key-enerji_mevsim_secimi [role="radio"] p {
        color: white !important;
        font-size: 17px !important;
        white-space: nowrap !important;
    }

    .st-key-enerji_mevsim_secimi [role="radio"][aria-checked="true"] {
        background: #FACC15 !important;
        border-color: #FACC15 !important;
    }

    .st-key-enerji_mevsim_secimi [role="radio"][aria-checked="true"] p {
        color: #111827 !important;
    }
    </style>
    """, unsafe_allow_html=True)

    secilen_mevsim = st.segmented_control(
        "Analiz edilecek mevsimi seçin",
        options=["İlkbahar", "Yaz", "Sonbahar", "Kış"],
        default="Yaz",
        selection_mode="single",
        key="enerji_mevsim_secimi"
    )

    mevsim_tarihleri = {
        "İlkbahar": "2023-03-21",
        "Yaz": "2023-06-21",
        "Sonbahar": "2023-09-23",
        "Kış": "2023-12-21"
    }

    secilen_enerji_tarihi = mevsim_tarihleri[secilen_mevsim]

    st.caption(
        f"Seçilen analiz tarihi: {secilen_enerji_tarihi}"
    )

    # 21 Haziran 2023 - K Blok kendi gölge analizi
    kendi_golge_sonuclari = []

    for veri in sonuclar:
        if str(veri["Tarih"]) != secilen_enerji_tarihi:
            continue

        yukseklik = veri["Güneş Yüksekliği (α)"]
        azimut = veri["Güneş Azimut Açısı (γs)"]

        if yukseklik <= 0 or azimut is None:
            continue

        for yuzey in on_cephe_yuzeyleri:
            noktalar = yuzey["kontrol_noktalari"]

            golgeli = sum(
                nokta_golgede_mi(
                    x, y, z, yukseklik, azimut,
                    kendi_golge_engelleri
                )
                for x, y, z in noktalar
            )

            kendi_golge_sonuclari.append({
                "Saat": veri["Saat (Türkiye)"],
                "Kenar No": yuzey["kenar_no"],
                "Gölge Oranı (%)": round(
                    100 * golgeli / len(noktalar), 2
                ),
                "Tahmini Gölgeli Alan (m²)": round(
                    yuzey["alan"] * golgeli / len(noktalar), 2
                )
            })

    st.subheader(f"{secilen_mevsim} - K Blok Kendi Gölgesi")

    if kendi_golge_sonuclari:
        st.dataframe(
            pd.DataFrame(kendi_golge_sonuclari),
            hide_index=True,
            use_container_width=True
        )
    else:
        st.warning(f"{secilen_mevsim} ({secilen_enerji_tarihi}) verisi bulunamadı.")

    # 21 Haziran 2023 - Komşu bina gölgeleri
    komsu_golge_sonuclari = []

    for veri in sonuclar:
        if str(veri["Tarih"]) != secilen_enerji_tarihi:
            continue

        yukseklik = veri["Güneş Yüksekliği (α)"]
        azimut = veri["Güneş Azimut Açısı (γs)"]

        if yukseklik <= 0 or azimut is None:
            continue

        for yuzey in on_cephe_yuzeyleri:
            noktalar = yuzey["kontrol_noktalari"]

            golgeli = sum(
                nokta_golgede_mi(
                    x, y, z, yukseklik, azimut,
                    komsu_geometrileri
                )
                for x, y, z in noktalar
            )

            oran = golgeli / len(noktalar)

            komsu_golge_sonuclari.append({
                "Saat": veri["Saat (Türkiye)"],
                "Kenar No": yuzey["kenar_no"],
                "Gölge Oranı (%)": round(oran * 100, 2),
                "Tahmini Gölgeli Alan (m²)": round(
                    yuzey["alan"] * oran, 2
                )
            })

    st.subheader(f"{secilen_mevsim} - Komşu Bina Gölgeleri")
    st.dataframe(
        pd.DataFrame(komsu_golge_sonuclari),
        hide_index=True,
        use_container_width=True
    )

    # 21 Haziran 2023 - Birleşik gölge analizi
    toplam_golge_sonuclari = []

    for veri in sonuclar:
        if str(veri["Tarih"]) != secilen_enerji_tarihi:
            continue

        yukseklik = veri["Güneş Yüksekliği (α)"]
        azimut = veri["Güneş Azimut Açısı (γs)"]

        if yukseklik <= 0 or azimut is None:
            continue

        for yuzey in on_cephe_yuzeyleri:
            kendi = 0
            komsu = 0
            ortak = 0
            toplam = 0

            noktalar = yuzey["kontrol_noktalari"]

            for x, y, z in noktalar:
                kendi_var = nokta_golgede_mi(
                    x, y, z, yukseklik, azimut,
                    kendi_golge_engelleri
                )

                komsu_var = nokta_golgede_mi(
                    x, y, z, yukseklik, azimut,
                    komsu_geometrileri
                )

                kendi += int(kendi_var)
                komsu += int(komsu_var)
                ortak += int(kendi_var and komsu_var)
                toplam += int(kendi_var or komsu_var)

            alan = yuzey["alan"]
            nokta_sayisi = len(noktalar)

            toplam_golge_sonuclari.append({
                "Saat": veri["Saat (Türkiye)"],
                "Kenar No": yuzey["kenar_no"],
                "Kendi Gölgesi (m²)": round(
                    alan * kendi / nokta_sayisi, 2
                ),
                "Komşu Gölgesi (m²)": round(
                    alan * komsu / nokta_sayisi, 2
                ),
                "Ortak Gölge (m²)": round(
                    alan * ortak / nokta_sayisi, 2
                ),
                "Toplam Gölge (m²)": round(
                    alan * toplam / nokta_sayisi, 2
                ),
                "Toplam Gölge Oranı (%)": round(
                    100 * toplam / nokta_sayisi, 2
                )
            })

    st.subheader(f"{secilen_mevsim} - Birleşik Gölge Analizi")

    st.dataframe(
        pd.DataFrame(toplam_golge_sonuclari),
        hide_index=True,
        use_container_width=True
    )

    # 21 Haziran 2023 - Dört cephe saatlik gölge grafiği
    st.subheader(f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Saatlik Gölge Oranları")

    golge_grafik_verileri = []

    for kayit in toplam_golge_sonuclari:
        kenar_no = kayit["Kenar No"]

        cephe = kblok_cephe_kenarlari[kenar_no - 1]["cephe_yonu"]

        golge_grafik_verileri.append({
            "Saat": kayit["Saat"],
            "Cephe": cephe,
            "Toplam Gölge (m²)": kayit["Toplam Gölge (m²)"],
            "Cephe Alanı (m²)": next(
                yuzey["alan"]
                for yuzey in on_cephe_yuzeyleri
                if yuzey["kenar_no"] == kenar_no
            )
        })

    grafik_df = pd.DataFrame(golge_grafik_verileri)

    if not grafik_df.empty:
        grafik_df = grafik_df.groupby(
            ["Saat", "Cephe"], as_index=False
        )[["Toplam Gölge (m²)", "Cephe Alanı (m²)"]].sum()

        grafik_df["Gölge Oranı (%)"] = (
            100
            * grafik_df["Toplam Gölge (m²)"]
            / grafik_df["Cephe Alanı (m²)"]
        )

        fig_golge = go.Figure()

        for cephe in [
            "Kuzeydoğu", "Güneydoğu",
            "Güneybatı", "Kuzeybatı"
        ]:
            veri = grafik_df[grafik_df["Cephe"] == cephe]

            fig_golge.add_trace(go.Scatter(
                x=veri["Saat"],
                y=veri["Gölge Oranı (%)"],
                mode="lines+markers",
                name=cephe
            ))

        fig_golge.update_layout(
            xaxis_title="Saat",
            yaxis_title="Gölge Oranı (%)",
            yaxis=dict(range=[0, 100]),
            height=450,
            hovermode="x unified",
            legend=dict(orientation="h", y=-0.25),
            margin=dict(l=20, r=20, t=30, b=70)
        )

        st.plotly_chart(
            fig_golge,
            use_container_width=True
        )

    # 12 kenar için yaklaşık gökyüzü görüş faktörü (SVF)
    st.subheader("12 Kenar - Gökyüzü Görüş Faktörü (SVF)")

    svf_engelleri = {
        **kendi_golge_engelleri,
        **komsu_geometrileri
    }

    svf_sonuclari = []

    for yuzey in on_cephe_yuzeyleri:
        kenar_no = yuzey["kenar_no"]
        cephe = kblok_cephe_kenarlari[kenar_no - 1]["cephe_yonu"]
        cephe_azimutu = cephe_yonleri[cephe]

        nokta_svfleri = []

        # Her kenar için 5 örnek kontrol noktası
        for nokta_indeksi in [2, 7, 12, 17, 22]:
            x, y, z = yuzey["kontrol_noktalari"][nokta_indeksi]
            x += 0.05 * math.sin(math.radians(cephe_azimutu))
            y += 0.05 * math.cos(math.radians(cephe_azimutu))

            toplam_agirlik = 0.0
            acik_agirlik = 0.0

            for azimut in range(0, 360, 10):
                fark = math.radians(azimut - cephe_azimutu)
                cephe_etkisi = max(0.0, math.cos(fark))

                if cephe_etkisi <= 0:
                    continue

                for yukseklik in range(5, 90, 10):
                    alpha = math.radians(yukseklik)

                    agirlik = cephe_etkisi * math.cos(alpha) ** 2
                    toplam_agirlik += agirlik

                    engelli = nokta_golgede_mi(
                        x, y, z,
                        yukseklik,
                        (azimut - 180) % 360,
                        svf_engelleri
                    )

                    if not engelli:
                        acik_agirlik += agirlik

            nokta_svfleri.append(
                acik_agirlik / toplam_agirlik
            )

        ortalama_svf = sum(nokta_svfleri) / len(nokta_svfleri)

        svf_sonuclari.append({
            "Kenar No": kenar_no,
            "Cephe": cephe,
            "Alan (m²)": yuzey["alan"],
            "SVF": ortalama_svf
        })

    svf_df = pd.DataFrame(svf_sonuclari)

    st.dataframe(
        svf_df.round(3),
        hide_index=True,
        use_container_width=True
    )

    # 31. Adım - Yayılı ışınımın gölgeli ve gölgesiz karşılaştırması
    st.subheader(f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Yayılı Işınım")

    # 12 kenarı dört cephe yönünde alan ağırlıklı birleştir
    svf_df["Ağırlıklı SVF"] = (
        svf_df["SVF"] * svf_df["Alan (m²)"]
    )

    cephe_svf = svf_df.groupby("Cephe").agg(
        toplam_alan=("Alan (m²)", "sum"),
        agirlikli_toplam=("Ağırlıklı SVF", "sum")
    )

    cephe_svf["SVF"] = (
        cephe_svf["agirlikli_toplam"]
        / cephe_svf["toplam_alan"]
    )

    if (
        "karsilastirma_tablosu" in locals()
        and not karsilastirma_tablosu.empty
    ):
        yayili_df = karsilastirma_tablosu.copy()

        yayili_df["TarihSaat"] = pd.to_datetime(
            yayili_df["Tarih / Saat"],
            format="%d.%m.%Y %H:%M",
            errors="coerce"
        )

        yayili_df = yayili_df[
            yayili_df["TarihSaat"].dt.date
            == pd.Timestamp(secilen_enerji_tarihi).date()
        ].copy()

        yayili_df = yayili_df.merge(
            cephe_svf[["SVF"]],
            left_on="Cephe",
            right_index=True,
            how="left",
            validate="many_to_one"
        )

        if not yayili_df.empty and yayili_df["SVF"].notna().all():
            yayili_df["Gölgesiz Yayılı (W/m²)"] = (
                yayili_df["Hesaplanan Yayılı"]
            )

            yayili_df["Gölgeli Yayılı (W/m²)"] = (
                yayili_df["Gölgesiz Yayılı (W/m²)"]
                * yayili_df["SVF"]
            )

            gunluk_yayili = yayili_df.groupby(
                "Cephe", as_index=False
            ).agg(
                SVF=("SVF", "first"),
                golgesiz=("Gölgesiz Yayılı (W/m²)", "sum"),
                golgeli=("Gölgeli Yayılı (W/m²)", "sum")
            )

            # Saatlik veriler için 1 saatlik zaman adımı
            gunluk_yayili["Gölgesiz (kWh/m²)"] = (
                gunluk_yayili["golgesiz"] / 1000
            )

            gunluk_yayili["Gölgeli (kWh/m²)"] = (
                gunluk_yayili["golgeli"] / 1000
            )

            gunluk_yayili["Kayıp (%)"] = (
                100 * (
                    gunluk_yayili["golgesiz"]
                    - gunluk_yayili["golgeli"]
                ) / gunluk_yayili["golgesiz"].replace(
                    0, float("nan")
                )
            ).fillna(0)

            st.dataframe(
                gunluk_yayili[[
                    "Cephe",
                    "SVF",
                    "Gölgesiz (kWh/m²)",
                    "Gölgeli (kWh/m²)",
                    "Kayıp (%)"
                ]].round(3),
                hide_index=True,
                use_container_width=True
            )
        else:
            st.warning(f"{secilen_mevsim} ({secilen_enerji_tarihi}) için eşleşen yayılı ışınım veya SVF verisi bulunamadı.")
    else:
        st.warning("Işınım karşılaştırma verisi bulunamadı.")

    # 32. Adım - Yansıyan ışınım için zemin gölge analizi
    st.subheader(f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Zemin Gölge Analizi")

    zemin_engelleri = {
        **kendi_golge_engelleri,
        **komsu_geometrileri
    }

    zemin_golge_sonuclari = []

    for veri in sonuclar:
        if str(veri["Tarih"]) != secilen_enerji_tarihi:
            continue

        yukseklik = veri["Güneş Yüksekliği (α)"]
        azimut = veri["Güneş Azimut Açısı (γs)"]

        if yukseklik <= 0 or azimut is None:
            continue

        for yuzey in on_cephe_yuzeyleri:
            kenar_no = yuzey["kenar_no"]
            kenar = kblok_cephe_kenarlari[kenar_no - 1]
            cephe = kenar["cephe_yonu"]

            yon = math.radians(kenar["dis_azimut"])

            x1, y1 = yuzey["baslangic"]
            x2, y2 = yuzey["bitis"]

            # Cephe önündeki yaklaşık zemin örnek noktaları
            noktalar = []

            for t in [0.25, 0.50, 0.75]:
                xm = x1 + t * (x2 - x1)
                ym = y1 + t * (y2 - y1)

                for mesafe in [2, 4, 6, 8, 10]:
                    x = xm + mesafe * math.sin(yon)
                    y = ym + mesafe * math.cos(yon)

                    p = Point(x, y)

                    # Bina içinde kalan noktaları zemin sayma
                    if any(
                        bilgi["poligon"].covers(p)
                        for bilgi in zemin_engelleri.values()
                    ):
                        continue

                    noktalar.append((x, y, 0.05))

            if not noktalar:
                # Önü başka bir çatıyla kaplı kenar: zemin gölgesi %0 varsayılır
                zemin_golge_sonuclari.append({
                    "Saat": veri["Saat (Türkiye)"],
                    "Kenar No": kenar_no,
                    "Cephe": cephe,
                    "Zemin Noktası": 0,
                    "Gölgeli Nokta": 0,
                    "Zemin Gölge Oranı (%)": 0.0,
                    "Veri Durumu": "Varsayım - %0 (önü çatı)"
                })
                continue

            golgeli = sum(
                nokta_golgede_mi(
                    x, y, z,
                    yukseklik, azimut,
                    zemin_engelleri
                )
                for x, y, z in noktalar
            )

            zemin_golge_sonuclari.append({
                "Saat": veri["Saat (Türkiye)"],
                "Kenar No": kenar_no,
                "Cephe": cephe,
                "Zemin Noktası": len(noktalar),
                "Gölgeli Nokta": golgeli,
                "Zemin Gölge Oranı (%)": round(
                    100 * golgeli / len(noktalar), 2
                )
            })

    zemin_golge_df = pd.DataFrame(zemin_golge_sonuclari)

    if not zemin_golge_df.empty:
        st.dataframe(
            zemin_golge_df,
            hide_index=True,
            use_container_width=True
        )
    else:
        st.warning("Zemin gölge verisi oluşturulamadı.")

    # 37. Adım - Gölgeli ve gölgesiz yansıyan ışınım
    st.subheader(f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Yansıyan Işınım Karşılaştırması")

    if (
        not zemin_golge_df.empty
        and "karsilastirma_tablosu" in locals()
        and not karsilastirma_tablosu.empty
    ):
        alanlar = pd.DataFrame([
            {
                "Kenar No": yuzey["kenar_no"],
                "Alan (m²)": yuzey["alan"]
            }
            for yuzey in on_cephe_yuzeyleri
        ])

        zemin_alan_df = zemin_golge_df.merge(
            alanlar,
            on="Kenar No",
            how="left",
            validate="many_to_one"
        )

        zemin_alan_df["Ağırlıklı Gölge"] = (
            zemin_alan_df["Zemin Gölge Oranı (%)"]
            * zemin_alan_df["Alan (m²)"]
        )

        cephe_zemin = zemin_alan_df.groupby(
            ["Saat", "Cephe"], as_index=False
        ).agg(
            golge_toplami=("Ağırlıklı Gölge", "sum"),
            alan_toplami=("Alan (m²)", "sum")
        )

        cephe_zemin["Zemin Gölge Oranı (%)"] = (
            cephe_zemin["golge_toplami"]
            / cephe_zemin["alan_toplami"]
        )

        yansiyan_df = karsilastirma_tablosu.copy()

        yansiyan_df["TarihSaat"] = pd.to_datetime(
            yansiyan_df["Tarih / Saat"],
            format="%d.%m.%Y %H:%M",
            errors="coerce"
        )

        yansiyan_df = yansiyan_df[
            yansiyan_df["TarihSaat"].dt.strftime("%Y-%m-%d")
            == secilen_enerji_tarihi
        ].copy()

        yansiyan_df["Saat"] = (
            yansiyan_df["TarihSaat"].dt.strftime("%H:00")
        )

        yansiyan_df = yansiyan_df.merge(
            cephe_zemin[[
                "Saat", "Cephe", "Zemin Gölge Oranı (%)"
            ]],
            on=["Saat", "Cephe"],
            how="left",
            validate="many_to_one"
        )

        # Güneşin olmadığı saatlerde zemin gölgesi kaydı aranmaz
        gunduz_saatleri = {
            veri["Saat (Türkiye)"]
            for veri in sonuclar
            if str(veri["Tarih"]) == secilen_enerji_tarihi
            and veri["Güneş Yüksekliği (α)"] > 0
        }

        gece_maskesi = ~yansiyan_df["Saat"].isin(gunduz_saatleri)

        yansiyan_df.loc[
            gece_maskesi, "Zemin Gölge Oranı (%)"
        ] = 0.0

        if (
            not yansiyan_df.empty
            and yansiyan_df["Zemin Gölge Oranı (%)"].notna().all()
        ):
            # Önceki izotropik model: albedo = 0.20
            albedo = 0.20

            ghi = (
                yansiyan_df["Hesaplanan Yansıyan"]
                * 2 / albedo
            )

            dhi = (
                yansiyan_df["Hesaplanan Yayılı"] * 2
            )

            # Yatay toplam ışınım içindeki doğrudan pay
            dogrudan_yatay = (ghi - dhi).clip(lower=0)

            dogrudan_payi = (
                dogrudan_yatay
                / ghi.replace(0, float("nan"))
            ).fillna(0).clip(0, 1)

            golge_orani = (
                yansiyan_df["Zemin Gölge Oranı (%)"]
                / 100
            )

            yansiyan_df["Gölgesiz Yansıyan (W/m²)"] = (
                yansiyan_df["Hesaplanan Yansıyan"]
            )

            yansiyan_df["Gölgeli Yansıyan (W/m²)"] = (
                yansiyan_df["Gölgesiz Yansıyan (W/m²)"]
                * (1 - dogrudan_payi * golge_orani)
            )

            gunluk_yansiyan = yansiyan_df.groupby(
                "Cephe", as_index=False
            ).agg(
                golgesiz=("Gölgesiz Yansıyan (W/m²)", "sum"),
                golgeli=("Gölgeli Yansıyan (W/m²)", "sum")
            )

            # Saatlik veriler: 1 saatlik zaman adımı
            gunluk_yansiyan["Gölgesiz (kWh/m²)"] = (
                gunluk_yansiyan["golgesiz"] / 1000
            )

            gunluk_yansiyan["Gölgeli (kWh/m²)"] = (
                gunluk_yansiyan["golgeli"] / 1000
            )

            gunluk_yansiyan["Kayıp (%)"] = (
                100 * (
                    gunluk_yansiyan["golgesiz"]
                    - gunluk_yansiyan["golgeli"]
                )
                / gunluk_yansiyan["golgesiz"].replace(
                    0, float("nan")
                )
            ).fillna(0)

            st.dataframe(
                gunluk_yansiyan[[
                    "Cephe",
                    "Gölgesiz (kWh/m²)",
                    "Gölgeli (kWh/m²)",
                    "Kayıp (%)"
                ]].round(3),
                hide_index=True,
                use_container_width=True
            )
        else:
            st.warning(
                "Yansıyan ışınım ile zemin gölge saatleri eşleşmedi."
            )
    else:
        st.warning(
            "Yansıyan ışınım için gerekli veriler bulunamadı."
        )

    # 38. Adım - Doğrudan ışınım karşılaştırması
    st.subheader(f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Doğrudan Işınım Karşılaştırması")

    if (
        not grafik_df.empty
        and "karsilastirma_tablosu" in locals()
        and not karsilastirma_tablosu.empty
    ):
        dogrudan_df = karsilastirma_tablosu.copy()

        dogrudan_df["TarihSaat"] = pd.to_datetime(
            dogrudan_df["Tarih / Saat"],
            format="%d.%m.%Y %H:%M",
            errors="coerce"
        )

        dogrudan_df = dogrudan_df[
            dogrudan_df["TarihSaat"].dt.strftime("%Y-%m-%d")
            == secilen_enerji_tarihi
        ].copy()

        dogrudan_df["Saat"] = (
            dogrudan_df["TarihSaat"].dt.strftime("%H:00")
        )

        dogrudan_df = dogrudan_df.merge(
            grafik_df[["Saat", "Cephe", "Gölge Oranı (%)"]],
            on=["Saat", "Cephe"],
            how="left",
            validate="one_to_one"
        )

        # Gece saatlerinde doğrudan ışınım yoktur
        gece = dogrudan_df["Hesaplanan Doğrudan"] <= 0

        dogrudan_df.loc[
            gece & dogrudan_df["Gölge Oranı (%)"].isna(),
            "Gölge Oranı (%)"
        ] = 0.0

        if (
            not dogrudan_df.empty
            and dogrudan_df["Gölge Oranı (%)"].notna().all()
        ):
            dogrudan_df["Gölgesiz Doğrudan (W/m²)"] = (
                dogrudan_df["Hesaplanan Doğrudan"]
                .clip(lower=0)
            )

            dogrudan_df["Gölgeli Doğrudan (W/m²)"] = (
                dogrudan_df["Gölgesiz Doğrudan (W/m²)"]
                * (
                    1 - dogrudan_df["Gölge Oranı (%)"] / 100
                )
            )

            gunluk_dogrudan = dogrudan_df.groupby(
                "Cephe", as_index=False
            ).agg(
                golgesiz=("Gölgesiz Doğrudan (W/m²)", "sum"),
                golgeli=("Gölgeli Doğrudan (W/m²)", "sum")
            )

            gunluk_dogrudan["Gölgesiz (kWh/m²)"] = (
                gunluk_dogrudan["golgesiz"] / 1000
            )

            gunluk_dogrudan["Gölgeli (kWh/m²)"] = (
                gunluk_dogrudan["golgeli"] / 1000
            )

            gunluk_dogrudan["Kayıp (%)"] = (
                100 * (
                    gunluk_dogrudan["golgesiz"]
                    - gunluk_dogrudan["golgeli"]
                )
                / gunluk_dogrudan["golgesiz"].replace(
                    0, float("nan")
                )
            ).fillna(0)

            st.dataframe(
                gunluk_dogrudan[[
                    "Cephe",
                    "Gölgesiz (kWh/m²)",
                    "Gölgeli (kWh/m²)",
                    "Kayıp (%)"
                ]].round(3),
                hide_index=True,
                use_container_width=True
            )
        else:
            st.warning(
                "Doğrudan ışınım için gündüz saatlerinde "
                "eksik gölge eşleşmesi var."
            )
    else:
        st.warning(
            "Doğrudan ışınım için gerekli veriler bulunamadı."
        )

    # 39. Adım - Toplam gölgeli ve gölgesiz enerji
    #st.subheader("21 Haziran 2023 - Toplam Güneş Enerjisi Karşılaştırması")

    gerekli_tablolar = [
        "gunluk_dogrudan",
        "gunluk_yayili",
        "gunluk_yansiyan"
    ]

    mevcut_degiskenler = locals().copy()

    if all(
        ad in mevcut_degiskenler
        and isinstance(mevcut_degiskenler[ad], pd.DataFrame)
        and not mevcut_degiskenler[ad].empty
        for ad in gerekli_tablolar
    ):
        # Doğrudan ışınım
        toplam_dogrudan = gunluk_dogrudan[[
            "Cephe",
            "Gölgesiz (kWh/m²)",
            "Gölgeli (kWh/m²)"
        ]].rename(columns={
            "Gölgesiz (kWh/m²)": "Doğrudan Gölgesiz",
            "Gölgeli (kWh/m²)": "Doğrudan Gölgeli"
        })

        # Yayılı ışınım
        toplam_yayili = gunluk_yayili[[
            "Cephe",
            "Gölgesiz (kWh/m²)",
            "Gölgeli (kWh/m²)"
        ]].rename(columns={
            "Gölgesiz (kWh/m²)": "Yayılı Gölgesiz",
            "Gölgeli (kWh/m²)": "Yayılı Gölgeli"
        })

        # Yansıyan ışınım
        toplam_yansiyan = gunluk_yansiyan[[
            "Cephe",
            "Gölgesiz (kWh/m²)",
            "Gölgeli (kWh/m²)"
        ]].rename(columns={
            "Gölgesiz (kWh/m²)": "Yansıyan Gölgesiz",
            "Gölgeli (kWh/m²)": "Yansıyan Gölgeli"
        })

        # Üç bileşeni cepheye göre birleştir
        toplam_enerji = (
            toplam_dogrudan
            .merge(
                toplam_yayili,
                on="Cephe",
                how="inner",
                validate="one_to_one"
            )
            .merge(
                toplam_yansiyan,
                on="Cephe",
                how="inner",
                validate="one_to_one"
            )
        )

        toplam_enerji["Gölgesiz Toplam (kWh/m²)"] = (
            toplam_enerji["Doğrudan Gölgesiz"]
            + toplam_enerji["Yayılı Gölgesiz"]
            + toplam_enerji["Yansıyan Gölgesiz"]
        )

        toplam_enerji["Gölgeli Toplam (kWh/m²)"] = (
            toplam_enerji["Doğrudan Gölgeli"]
            + toplam_enerji["Yayılı Gölgeli"]
            + toplam_enerji["Yansıyan Gölgeli"]
        )

        toplam_enerji["Enerji Kaybı (kWh/m²)"] = (
            toplam_enerji["Gölgesiz Toplam (kWh/m²)"]
            - toplam_enerji["Gölgeli Toplam (kWh/m²)"]
        )

        toplam_enerji["Kayıp (%)"] = (
            100
            * toplam_enerji["Enerji Kaybı (kWh/m²)"]
            / toplam_enerji[
                "Gölgesiz Toplam (kWh/m²)"
            ].replace(0, float("nan"))
        ).fillna(0)

        cephe_sirasi = [
            "Kuzeydoğu",
            "Güneydoğu",
            "Güneybatı",
            "Kuzeybatı"
        ]

        toplam_enerji["Cephe"] = pd.Categorical(
            toplam_enerji["Cephe"],
            categories=cephe_sirasi,
            ordered=True
        )

        toplam_enerji = toplam_enerji.sort_values("Cephe")

        if (
            len(toplam_enerji) == 4
            and toplam_enerji["Cephe"].notna().all()
        ):
             pass

        else:
            st.warning(
                "Dört cephenin tamamı enerji tablolarında eşleşmedi."
            )
    else:
        st.warning(
            "Toplam enerji hesabı için gerekli ışınım tabloları eksik."
        )

    # 40. Adım - İnce sütunlu enerji grafiği ve kayıp oranları
    if (
        "toplam_enerji" in locals()
        and isinstance(toplam_enerji, pd.DataFrame)
        and not toplam_enerji.empty
    ):
       # st.subheader(
       #     "21 Haziran 2023 - Gölgeli ve Gölgesiz Enerji Grafiği"
       # )

        df_grafik = toplam_enerji.copy().reset_index(drop=True)

        cepheler = df_grafik["Cephe"].astype(str).tolist()
        golgesiz = df_grafik["Gölgesiz Toplam (kWh/m²)"]
        golgeli = df_grafik["Gölgeli Toplam (kWh/m²)"]
        kayip = df_grafik["Kayıp (%)"]

        fig_enerji = go.Figure()

        # Mavi sütunlar - Gölgesiz enerji
        fig_enerji.add_trace(go.Bar(
            x=cepheler,
            y=golgesiz,
            name="Gölgesiz",
            marker=dict(color="#60A5FA"),
            width=0.22,
            offsetgroup="1",
            text=[f"{v:.2f}" for v in golgesiz],
            textposition="outside",
            textfont=dict(size=12, color="#111827"),
            cliponaxis=False,
            hovertemplate=(
                "%{x}<br>Gölgesiz: %{y:.3f} kWh/m²"
                "<extra></extra>"
            )
        ))

        # Sarı sütunlar - Gölgeli enerji
        fig_enerji.add_trace(go.Bar(
            x=cepheler,
            y=golgeli,
            name="Gölgeli",
            marker=dict(color="#FACC15"),
            width=0.22,
            offsetgroup="2",
            text=[f"{v:.2f}" for v in golgeli],
            textposition="outside",
            textfont=dict(size=12, color="#111827"),
            cliponaxis=False,
            hovertemplate=(
                "%{x}<br>Gölgeli: %{y:.3f} kWh/m²"
                "<extra></extra>"
            )
        ))

        # Turuncu çerçeveli kayıp yüzdesi etiketleri
        for i, cephe in enumerate(cepheler):
            en_yuksek = max(
                float(golgesiz.iloc[i]),
                float(golgeli.iloc[i])
            )

            fig_enerji.add_annotation(
                x=cephe,
                y=en_yuksek + 0.48,
                text=f"<b>Kayıp: %{float(kayip.iloc[i]):.1f}</b>",
                showarrow=False,
                font=dict(
                    size=13,
                    color="#C2410C"
                ),
                bgcolor="#FFF7ED",
                bordercolor="#F97316",
                borderwidth=1.5,
                borderpad=7,
                xanchor="center",
                yanchor="bottom"
            )

        # Grafik tasarımı
        fig_enerji.update_layout(
            barmode="group",
            bargap=0.48,
            bargroupgap=0.08,
            height=590,
            plot_bgcolor="white",
            paper_bgcolor="white",
            font=dict(
                family="Arial",
                size=13,
                color="#111827"
            ),
            xaxis_title="Cepheler",
            yaxis_title="Günlük Enerji (kWh/m²)",
            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.02,
                xanchor="center",
                x=0.5,
                font=dict(size=14)
            ),
            margin=dict(
                l=75,
                r=35,
                t=90,
                b=80
            ),
            showlegend=True
        )

        fig_enerji.update_xaxes(
            type="category",
            categoryorder="array",
            categoryarray=cepheler,
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=False,
            tickfont=dict(size=13)
        )

        fig_enerji.update_yaxes(
            range=[0, max(golgesiz.max(), golgeli.max()) + 1.15],
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=True,
            gridcolor="#E5E7EB",
            gridwidth=1,
            zeroline=False,
            tickfont=dict(size=12)
        )

         #st.plotly_chart(
          #   fig_enerji,
          #   use_container_width=True
       #  )
            # 41. Adım - Cephe Bazında Enerji Kaybı (%) Grafiği
    if (
        "toplam_enerji" in locals()
        and isinstance(toplam_enerji, pd.DataFrame)
        and not toplam_enerji.empty
    ):
        # st.subheader("21 Haziran 2023 - Cephe Bazında Enerji Kaybı (%)")
        #st.caption("21 Haziran 2023 günlük enerji kaybı oranları · Mevcut model sonuçları")

        df_kayip = toplam_enerji.copy().reset_index(drop=True)

        fig_kayip = go.Figure()

        fig_kayip.add_trace(go.Bar(
            x=df_kayip["Cephe"].astype(str),
            y=df_kayip["Kayıp (%)"],
            name="Enerji Kaybı",
            marker=dict(color="#60A5FA"),
            width=0.22,
            text=[f"%{v:.2f}" for v in df_kayip["Kayıp (%)"]],
            textposition="outside",
            textfont=dict(size=12, color="#111827"),
            cliponaxis=False,
            hovertemplate="%{x}<br>Enerji Kaybı: %{y:.2f}%<extra></extra>"
        ))

        fig_kayip.update_layout(
            height=520,
            plot_bgcolor="white",
            paper_bgcolor="white",
            font=dict(
                family="Arial",
                size=13,
                color="#111827"
            ),
            xaxis_title="Cepheler",
            yaxis_title="Enerji Kaybı (%)",
            showlegend=False,
            margin=dict(l=70, r=30, t=50, b=80)
        )

        fig_kayip.update_xaxes(
            type="category",
            categoryorder="array",
            categoryarray=df_kayip["Cephe"].astype(str).tolist(),
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=False,
            tickfont=dict(size=13)
        )

        fig_kayip.update_yaxes(
            range=[0, max(df_kayip["Kayıp (%)"].max() + 5, 10)],
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=True,
            gridcolor="#E5E7EB",
            gridwidth=1,
            zeroline=False,
            tickfont=dict(size=12)
        )

       # st.plotly_chart(fig_kayip, use_container_width=True)

    # 42. Adım - Cephe alanlarına göre toplam günlük enerji (kWh)
    if (
        "toplam_enerji" in locals()
        and "svf_df" in locals()
        and isinstance(toplam_enerji, pd.DataFrame)
        and isinstance(svf_df, pd.DataFrame)
        and not toplam_enerji.empty
        and not svf_df.empty
    ):
        st.subheader(
            f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Cephelere Gelen Toplam Günlük Güneş Enerjisi"
        )

        # 12 kenarın alanlarını cephe yönlerine göre topla
        cephe_alanlari = (
            svf_df.groupby("Cephe", as_index=False)["Alan (m²)"]
            .sum()
            .rename(columns={"Alan (m²)": "Toplam Cephe Alanı (m²)"})
        )

        # Enerji değerlerini cephe alanlarıyla birleştir
        cephe_toplam_enerji = toplam_enerji.merge(
            cephe_alanlari,
            on="Cephe",
            how="inner",
            validate="one_to_one"
        )

        # kWh/m² × m² = kWh
        cephe_toplam_enerji["Gölgesiz Enerji (kWh)"] = (
            cephe_toplam_enerji["Gölgesiz Toplam (kWh/m²)"]
            * cephe_toplam_enerji["Toplam Cephe Alanı (m²)"]
        )

        cephe_toplam_enerji["Gölgeli Enerji (kWh)"] = (
            cephe_toplam_enerji["Gölgeli Toplam (kWh/m²)"]
            * cephe_toplam_enerji["Toplam Cephe Alanı (m²)"]
        )

        cephe_toplam_enerji["Enerji Kaybı (kWh)"] = (
            cephe_toplam_enerji["Gölgesiz Enerji (kWh)"]
            - cephe_toplam_enerji["Gölgeli Enerji (kWh)"]
        )

        # 52. Adım - Mevsimlik cephe enerjisi sonuçlarını sakla
        if "mevsim_enerji_kayitlari" not in st.session_state:
            st.session_state.mevsim_enerji_kayitlari = {}

        hesaplanan_tarihler = {
            str(veri["Tarih"]) for veri in sonuclar
        }

        if (
            secilen_enerji_tarihi in hesaplanan_tarihler
            and len(cephe_toplam_enerji) == 4
        ):
            st.session_state.mevsim_enerji_kayitlari[secilen_mevsim] = {
                "Tarih": secilen_enerji_tarihi,
                "Gölgesiz Enerji (kWh)": float(
                    cephe_toplam_enerji["Gölgesiz Enerji (kWh)"].sum()
                ),
                "Gölgeli Enerji (kWh)": float(
                    cephe_toplam_enerji["Gölgeli Enerji (kWh)"].sum()
                ),
                "Enerji Kaybı (kWh)": float(
                    cephe_toplam_enerji["Enerji Kaybı (kWh)"].sum()
                )
            }
        st.dataframe(
            cephe_toplam_enerji[[
                "Cephe",
                "Toplam Cephe Alanı (m²)",
                "Gölgesiz Enerji (kWh)",
                "Gölgeli Enerji (kWh)",
                "Enerji Kaybı (kWh)",
                "Kayıp (%)"
            ]].round(3),
            use_container_width=True,
            hide_index=True
        )

        if len(cephe_toplam_enerji) != len(toplam_enerji):
            st.warning(
                "Bazı cephelerin alan veya enerji verileri eşleşmedi."
            )

   
    # 44. Adım - Gerçek cephe alanlarına göre gölgeli ve gölgesiz enerji grafiği
    if (
        "cephe_toplam_enerji" in locals()
        and isinstance(cephe_toplam_enerji, pd.DataFrame)
        and not cephe_toplam_enerji.empty
    ):
        st.subheader(
            f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Cephe Alanlarına Göre "
            "Gölgeli ve Gölgesiz Enerji Grafiği"
        )

        df_alan = cephe_toplam_enerji.copy().reset_index(drop=True)

        cepheler = df_alan["Cephe"].astype(str).tolist()
        golgesiz = df_alan["Gölgesiz Enerji (kWh)"]
        golgeli = df_alan["Gölgeli Enerji (kWh)"]
        kayip = df_alan["Kayıp (%)"]

        fig_alan = go.Figure()

        fig_alan.add_trace(go.Bar(
            x=cepheler,
            y=golgesiz,
            name="Gölgesiz",
            marker=dict(color="#60A5FA"),
            width=0.22,
            offsetgroup="1",
            text=[f"{v:.2f}" for v in golgesiz],
            textposition="outside",
            textfont=dict(size=12, color="#111827"),
            cliponaxis=False
        ))

        fig_alan.add_trace(go.Bar(
            x=cepheler,
            y=golgeli,
            name="Gölgeli",
            marker=dict(color="#FACC15"),
            width=0.22,
            offsetgroup="2",
            text=[f"{v:.2f}" for v in golgeli],
            textposition="outside",
            textfont=dict(size=12, color="#111827"),
            cliponaxis=False
        ))

        # Önceki grafikteki turuncu kayıp kutuları
        for i, cephe in enumerate(cepheler):
            en_yuksek = max(
                float(golgesiz.iloc[i]),
                float(golgeli.iloc[i])
            )

            fig_alan.add_annotation(
                x=cephe,
                y=en_yuksek + 180,
                text=f"<b>Kayıp: %{float(kayip.iloc[i]):.1f}</b>",
                showarrow=False,
                font=dict(size=13, color="#C2410C"),
                bgcolor="#FFF7ED",
                bordercolor="#F97316",
                borderwidth=1.5,
                borderpad=7,
                xanchor="center",
                yanchor="bottom"
            )

        fig_alan.update_layout(
            barmode="group",
            bargap=0.48,
            bargroupgap=0.08,
            height=590,
            plot_bgcolor="white",
            paper_bgcolor="white",
            font=dict(
                family="Arial",
                size=13,
                color="#111827"
            ),
            xaxis_title="Cepheler",
            yaxis_title="Günlük Enerji (kWh)",
            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.02,
                xanchor="center",
                x=0.5,
                font=dict(size=14)
            ),
            margin=dict(l=75, r=35, t=90, b=80)
        )

        fig_alan.update_xaxes(
            type="category",
            categoryorder="array",
            categoryarray=cepheler,
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=False,
            tickfont=dict(size=13)
        )

        fig_alan.update_yaxes(
            range=[0, float(golgesiz.max()) + 450],
            showline=True,
            linewidth=1.5,
            linecolor="#374151",
            showgrid=True,
            gridcolor="#E5E7EB",
            zeroline=False,
            tickfont=dict(size=12)
        )

        st.plotly_chart(
            fig_alan,
            use_container_width=True
        )

        # Enerji kayıplarının ayrı tablosu
        st.subheader(
            f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Cephe Bazında Toplam Enerji Kayıpları"
        )

        st.dataframe(
            df_alan[[
                "Cephe",
                "Toplam Cephe Alanı (m²)",
                "Enerji Kaybı (kWh)",
                "Kayıp (%)"
            ]].round(3),
            use_container_width=True,
            hide_index=True
        )
         # 43. Adım - Gerçek cephe alanlarına göre enerji kaybı grafiği
        if (
                "cephe_toplam_enerji" in locals()
                and isinstance(cephe_toplam_enerji, pd.DataFrame)
                and not cephe_toplam_enerji.empty
            ):
                st.subheader(
                    f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Cephe Bazında Toplam Enerji Kaybı (kWh)"
                )
        
                df_kayip_kwh = cephe_toplam_enerji.copy()
        
                fig_kayip_kwh = go.Figure()
        
                fig_kayip_kwh.add_trace(go.Bar(
                    x=df_kayip_kwh["Cephe"].astype(str),
                    y=df_kayip_kwh["Enerji Kaybı (kWh)"],
                    marker_color="#60A5FA",
                    width=0.22,
                    text=[
                        f"{v:.2f}"
                        for v in df_kayip_kwh["Enerji Kaybı (kWh)"]
                    ],
                    textposition="outside",
                    textfont=dict(size=13, color="#111827"),
                    cliponaxis=False,
                    hovertemplate=(
                        "%{x}<br>Toplam enerji kaybı: "
                        "%{y:.3f} kWh<extra></extra>"
                    )
                ))
        
                fig_kayip_kwh.update_layout(
                    height=520,
                    plot_bgcolor="white",
                    paper_bgcolor="white",
                    font=dict(
                        family="Arial",
                        size=13,
                        color="#111827"
                    ),
                    xaxis_title="Cepheler",
                    yaxis_title="Enerji Kaybı (kWh)",
                    showlegend=False,
                    margin=dict(l=75, r=30, t=50, b=80)
                )
        
                fig_kayip_kwh.update_xaxes(
                    type="category",
                    categoryorder="array",
                    categoryarray=df_kayip_kwh["Cephe"].astype(str).tolist(),
                    showline=True,
                    linewidth=1.5,
                    linecolor="#374151",
                    showgrid=False,
                    tickfont=dict(size=13)
                )
        
                fig_kayip_kwh.update_yaxes(
                    range=[
                        0,
                        max(df_kayip_kwh["Enerji Kaybı (kWh)"]) * 1.15
                    ],
                    showline=True,
                    linewidth=1.5,
                    linecolor="#374151",
                    showgrid=True,
                    gridcolor="#E5E7EB",
                    zeroline=False,
                    tickfont=dict(size=12)
                )
        
                st.plotly_chart(
                    fig_kayip_kwh,
                    use_container_width=True
                )

    # 46. Adım - Pencerelerden günlük güneş ısı kazancı (q_g)
    if (
        "cephe_toplam_enerji" in locals()
        and isinstance(cephe_toplam_enerji, pd.DataFrame)
        and not cephe_toplam_enerji.empty
    ):
        st.subheader(
            f"{secilen_mevsim} ({secilen_enerji_tarihi}) - Pencerelerden Güneş Isı Kazancı (q_g)"
        )

        # Fotoğraflara dayalı tahmini cam oranları
        cam_oranlari = {
            "Kuzeydoğu": 0.20,
            "Güneydoğu": 0.25,
            "Güneybatı": 0.60,
            "Kuzeybatı": 0.20
        }

        # Varsayılan cam güneş enerjisi geçirgenliği
        g_degeri = 0.60

        pencere_tablo = cephe_toplam_enerji.copy()

        pencere_tablo["Cam Oranı (%)"] = (
            pencere_tablo["Cephe"].map(cam_oranlari) * 100
        )

        pencere_tablo["Pencere Alanı (m²)"] = (
            pencere_tablo["Toplam Cephe Alanı (m²)"]
            * pencere_tablo["Cam Oranı (%)"] / 100
        )

        pencere_tablo["Gölgesiz q_g (kWh)"] = (
            pencere_tablo["Gölgesiz Toplam (kWh/m²)"]
            * pencere_tablo["Pencere Alanı (m²)"]
            * g_degeri
        )

        pencere_tablo["Gölgeli q_g (kWh)"] = (
            pencere_tablo["Gölgeli Toplam (kWh/m²)"]
            * pencere_tablo["Pencere Alanı (m²)"]
            * g_degeri
        )

        pencere_tablo["Isı Kazancı Azalması (kWh)"] = (
            pencere_tablo["Gölgesiz q_g (kWh)"]
            - pencere_tablo["Gölgeli q_g (kWh)"]
        )

        # 53. Adım - Mevsimlik pencere ısı kazancı kayıtları
        if "mevsim_qg_kayitlari" not in st.session_state:
            st.session_state.mevsim_qg_kayitlari = {}

        hesaplanan_tarihler = {
            str(veri["Tarih"]) for veri in sonuclar
        }

        if (
            secilen_enerji_tarihi in hesaplanan_tarihler
            and len(pencere_tablo) == 4
        ):
            st.session_state.mevsim_qg_kayitlari[secilen_mevsim] = {
                "Tarih": secilen_enerji_tarihi,
                "Pencere Alanı (m²)": float(
                    pencere_tablo["Pencere Alanı (m²)"].sum()
                ),
                "Gölgesiz q_g (kWh)": float(
                    pencere_tablo["Gölgesiz q_g (kWh)"].sum()
                ),
                "Gölgeli q_g (kWh)": float(
                    pencere_tablo["Gölgeli q_g (kWh)"].sum()
                ),
                "Isı Kazancı Azalması (kWh)": float(
                    pencere_tablo["Isı Kazancı Azalması (kWh)"].sum()
                )
            }


        st.dataframe(
            pencere_tablo[[
                "Cephe",
                "Cam Oranı (%)",
                "Pencere Alanı (m²)",
                "Gölgesiz q_g (kWh)",
                "Gölgeli q_g (kWh)",
                "Isı Kazancı Azalması (kWh)"
            ]].round(2),
            use_container_width=True,
            hide_index=True
        )

        st.caption(
            "Cam oranları fotoğraflardan tahmin edilmiştir. "
            "Cam g değeri 0,60 varsayılmıştır. "
            f"Sonuçlar {secilen_mevsim} ({secilen_enerji_tarihi}) için yaklaşık günlük değerlerdir."
        )

        # 47. Adım - Toplam q_g tablosu ve karşılaştırma grafiği

        toplam_qg = pd.DataFrame([{
            "Toplam Pencere Alanı (m²)": pencere_tablo["Pencere Alanı (m²)"].sum(),
            "Gölgesiz q_g (kWh)": pencere_tablo["Gölgesiz q_g (kWh)"].sum(),
            "Gölgeli q_g (kWh)": pencere_tablo["Gölgeli q_g (kWh)"].sum(),
            "Isı Kazancı Azalması (kWh)": pencere_tablo[
                "Isı Kazancı Azalması (kWh)"
            ].sum()
        }])

        st.markdown(f"#### 📊 {secilen_mevsim} ({secilen_enerji_tarihi}) - Toplam Pencere Güneş Isı Kazancı")

        st.dataframe(
            toplam_qg.round(2),
            use_container_width=True,
            hide_index=True
        )

        st.markdown(
            f"#### ☀️ {secilen_mevsim} ({secilen_enerji_tarihi}) - Cephelere Göre Gölgeli ve Gölgesiz Güneş Isı Kazancı"
        )

        fig_qg = go.Figure()

        # Mavi sütunlar - Gölgesiz
        fig_qg.add_trace(go.Bar(
            x=pencere_tablo["Cephe"],
            y=pencere_tablo["Gölgesiz q_g (kWh)"],
            name="Gölgesiz",
            marker_color="#3B82F6",
            width=0.18,
            text=pencere_tablo["Gölgesiz q_g (kWh)"].map(
                lambda x: f"{x:.2f}".replace(".", ",")
            ),
            textposition="outside",
            textfont=dict(size=13, color="#111827"),
            cliponaxis=False,
            offsetgroup="golgesiz"
        ))

        # Sarı sütunlar - Gölgeli
        fig_qg.add_trace(go.Bar(
            x=pencere_tablo["Cephe"],
            y=pencere_tablo["Gölgeli q_g (kWh)"],
            name="Gölgeli",
            marker_color="#FACC15",
            width=0.18,
            text=pencere_tablo["Gölgeli q_g (kWh)"].map(
                lambda x: f"{x:.2f}".replace(".", ",")
            ),
            textposition="inside",
            insidetextanchor="end",
            textfont=dict(size=13, color="#111827"),
            offsetgroup="golgeli"
        ))

        fig_qg.update_layout(
            barmode="group",
            bargap=0.35,
            bargroupgap=0.12,
            height=500,

            xaxis=dict(
                title="Cepheler",
                tickfont=dict(size=14, color="#111827"),
                title_font=dict(size=15, color="#111827"),
                showgrid=False,
                linecolor="#374151"
            ),

            yaxis=dict(
                title="Güneş Isı Kazancı (kWh)",
                tickfont=dict(size=13, color="#111827"),
                title_font=dict(size=15, color="#111827"),
                gridcolor="#E5E7EB",
                rangemode="tozero",
                range=[
                    0,
                    max(
                        pencere_tablo["Gölgesiz q_g (kWh)"].max(),
                        pencere_tablo["Gölgeli q_g (kWh)"].max()
                    ) * 1.25
                ]
            ),

            legend=dict(
                orientation="h",
                yanchor="bottom",
                y=1.04,
                xanchor="center",
                x=0.5,
                font=dict(size=13, color="#111827")
            ),

            plot_bgcolor="#FFFFFF",
            paper_bgcolor="#FFFFFF",
            font=dict(color="#111827"),
            margin=dict(t=80, b=60, l=70, r=30)
        )

        st.plotly_chart(
            fig_qg,
            use_container_width=True
        )

        # 52. Adım - Dört mevsim enerji karşılaştırma tablosu
        st.markdown("### 📊 Dört Mevsim Cephe Enerji Karşılaştırması")

        mevsim_kayitlari = st.session_state.get(
            "mevsim_enerji_kayitlari", {}
        )

        if mevsim_kayitlari:
            mevsim_karsilastirma = pd.DataFrame([
                {
                    "Mevsim": mevsim,
                    **mevsim_kayitlari[mevsim]
                }
                for mevsim in [
                    "İlkbahar", "Yaz", "Sonbahar", "Kış"
                ]
                if mevsim in mevsim_kayitlari
            ])

            mevsim_karsilastirma["Kayıp (%)"] = (
                100
                * mevsim_karsilastirma["Enerji Kaybı (kWh)"]
                / mevsim_karsilastirma["Gölgesiz Enerji (kWh)"]
            )

            st.dataframe(
                mevsim_karsilastirma.round(2),
                hide_index=True,
                use_container_width=True
            )

        else:
            st.info("Henüz kaydedilmiş mevsim enerji sonucu yok.")

        # 53. Adım - Dört mevsim pencere ısı kazancı karşılaştırması
        st.markdown("### ☀️ Dört Mevsim Pencere Güneş Isı Kazancı (q_g)")

        qg_kayitlari = st.session_state.get(
            "mevsim_qg_kayitlari", {}
        )

        if qg_kayitlari:
            qg_karsilastirma = pd.DataFrame([
                {
                    "Mevsim": mevsim,
                    **qg_kayitlari[mevsim]
                }
                for mevsim in ["İlkbahar", "Yaz", "Sonbahar", "Kış"]
                if mevsim in qg_kayitlari
            ])

            st.dataframe(
                qg_karsilastirma.round(2),
                hide_index=True,
                use_container_width=True
            )

        else:
            st.info("Henüz kaydedilmiş pencere ısı kazancı sonucu yok.")
            # 54. Adım - Çatı GES ve nSEB Analizi
with kademe4:
    st.markdown("### 🏢 K Blok - Çatı GES ve nSEB Analizi")
    st.subheader("1. Çatı Alanlarının Hesaplanması")

    # 54. Adım - KML çatı poligonlarının alanları
    cati_alan_sonuclari = []

    for cati_adi, poligon in kblok_cati_poligonlari.items():
        cati_alan_sonuclari.append({
            "Çatı Bölümü": cati_adi,
            "Alan (m²)": round(poligon.area, 2)
        })

    cati_alan_df = pd.DataFrame(cati_alan_sonuclari)

    st.dataframe(
        cati_alan_df,
        hide_index=True,
        use_container_width=True
    )

    # 54. Adım - Çatı poligonlarının çakışma kontrolü
    from itertools import combinations

    cati_cakisma_sonuclari = []

    for (ad1, poligon1), (ad2, poligon2) in combinations(
        kblok_cati_poligonlari.items(), 2
    ):
        ortak_alan = poligon1.intersection(poligon2).area

        cati_cakisma_sonuclari.append({
            "Çatı Bölümü 1": ad1,
            "Çatı Bölümü 2": ad2,
            "Çakışan Alan (m²)": round(ortak_alan, 2)
        })

    cati_cakisma_df = pd.DataFrame(cati_cakisma_sonuclari)

    st.subheader("2. Çatı Poligonları Çakışma Kontrolü")

    st.dataframe(
        cati_cakisma_df,
        hide_index=True,
        use_container_width=True
    )
    # 57. Adım - Çatı geometrilerinin görselleştirilmesi

    st.subheader("5. Çatı Geometrisi ve Panel Yerleşim Analizi")

    fig_cati = go.Figure()

    cati_renkleri = {
        "Ana Çatı": "#3B82F6",
        "Arka Çıkıntı 18m": "#F59E0B",
        "Arka Çıkıntı 21m": "#EF4444",
        "Ön Alçak Kademe 1": "#10B981",
        "Ön Alçak Kademe 2": "#A855F7"
    }

    for cati_adi, geometri in kblok_cati_poligonlari.items():

        poligonlar = (
            list(geometri.geoms)
            if geometri.geom_type == "MultiPolygon"
            else [geometri]
        )

        for poligon in poligonlar:
            x, y = poligon.exterior.xy

            fig_cati.add_trace(go.Scatter(
                x=list(x),
                y=list(y),
                mode="lines",
                fill="toself",
                name=cati_adi,
                line=dict(
                    color=cati_renkleri[cati_adi],
                    width=2
                ),
                fillcolor=cati_renkleri[cati_adi],
                opacity=0.45,
                showlegend=True
            ))

    fig_cati.update_layout(
        title="K Blok - Çatı Bölümlerinin Üstten Görünümü",
        template="plotly_white",
        height=650,
        xaxis_title="X (m)",
        yaxis_title="Y (m)",
        xaxis=dict(scaleanchor="y", scaleratio=1),
        legend=dict(orientation="h", y=1.08),
        margin=dict(l=40, r=30, t=90, b=40)
    )

    # 57. Adım - Çatı grafiğini ortala ve yakınlaştır
    tum_x = []
    tum_y = []

    for geometri in kblok_cati_poligonlari.values():
        min_x, min_y, max_x, max_y = geometri.bounds
        tum_x.extend([min_x, max_x])
        tum_y.extend([min_y, max_y])

    x_min, x_max = min(tum_x), max(tum_x)
    y_min, y_max = min(tum_y), max(tum_y)

    merkez_x = (x_min + x_max) / 2
    merkez_y = (y_min + y_max) / 2

    genislik = x_max - x_min
    yukseklik = y_max - y_min

    # Eşit ölçek için ortak görünüm aralığı
    gorunum_boyutu = max(genislik, yukseklik) * 1.15

    fig_cati.update_xaxes(
        range=[
            merkez_x - gorunum_boyutu / 2,
            merkez_x + gorunum_boyutu / 2
        ],
        constrain="domain"
    )

    fig_cati.update_yaxes(
        range=[
            merkez_y - gorunum_boyutu / 2,
            merkez_y + gorunum_boyutu / 2
        ],
        scaleanchor="x",
        scaleratio=1
    )


    st.plotly_chart(
        fig_cati,
        use_container_width=True
    )
    # 58. Adım - Çatı kenar güvenlik boşluğu analizi

    st.subheader("6. Panel Yerleşimi - Çatı Kenar Boşlukları")

    kenar_boslugu = st.slider(
        "Çatı kenarlarından bırakılacak boşluk (m)",
        min_value=0.0,
        max_value=2.0,
        value=0.5,
        step=0.1,
        key="ges_kenar_boslugu"
    )

    guvenli_cati_poligonlari = {}
    guvenli_alan_sonuclari = []

    for cati_adi, poligon in kblok_cati_poligonlari.items():

        guvenli_poligon = poligon.buffer(-kenar_boslugu)

        guvenli_cati_poligonlari[cati_adi] = guvenli_poligon

        guvenli_alan_sonuclari.append({
            "Çatı Bölümü": cati_adi,
            "Brüt Alan (m²)": poligon.area,
            "Kenar Boşluğu (m)": kenar_boslugu,
            "Kenar Boşluğu Sonrası Alan (m²)": guvenli_poligon.area
        })

    guvenli_alan_df = pd.DataFrame(guvenli_alan_sonuclari)

    st.dataframe(
        guvenli_alan_df.round(2),
        hide_index=True,
        use_container_width=True
    )

    st.caption(
        "Bu alanlar yalnızca çatı kenar boşluğu dikkate alınarak "
        "hesaplanmıştır. Bakım yolları, itfaiye erişimi ve çatı "
        "ekipmanlarının çevresindeki boşluklar henüz düşülmemiştir."
    )

    # 58. Adım - Bakım yolları için ön yerleşim senaryosu
    erisim_bolumu = "Arka Çıkıntı 21m"
    erisim_yuksekligi = 21.0
    # 58. Adım - Bakım yollarının çatı planında gösterilmesi

    st.subheader("8. Çatı Güvenlik Boşlukları ve Bakım Yolları")

    fig_bakim = go.Figure()
    gosterilen_etiketler = set()

    def geometri_ciz(geometri, renk, ad, dolgu=True):
        if geometri.is_empty:
            return

        if geometri.geom_type == "Polygon":
            poligonlar = [geometri]
        elif geometri.geom_type == "MultiPolygon":
            poligonlar = list(geometri.geoms)
        else:
            return

        for i, poligon in enumerate(poligonlar):
            x, y = poligon.exterior.xy

            fig_bakim.add_trace(go.Scatter(
                x=list(x),
                y=list(y),
                mode="lines",
                fill="toself" if dolgu else "none",
                fillcolor=renk,
                line=dict(
                    color=renk,
                    width=2
                ),
                name=ad,
                legendgroup=ad,
                showlegend=(ad not in gosterilen_etiketler and i == 0),
                hovertemplate=ad + "<extra></extra>"
            ))
            gosterilen_etiketler.add(ad)

    # 1. Brüt çatı sınırları
    for ad, poligon in kblok_cati_poligonlari.items():
        geometri_ciz(
            poligon,
            "rgba(150,150,150,0.30)",
            "Brüt Çatı",
            True
        )

    # 2. Kenar boşluğu sonrası güvenli alanlar
    for ad, poligon in guvenli_cati_poligonlari.items():
        geometri_ciz(
            poligon,
            "rgba(34,197,94,0.55)",
            "Kenar Boşluğu Sonrası Alan",
            True
        )

    # 4. Çatı dış sınırlarını belirginleştir
    for ad, poligon in kblok_cati_poligonlari.items():
        geometri_ciz(
            poligon,
            "rgba(30,41,59,1)",
            "Çatı Dış Sınırı",
            False
        )

    # Eksenleri eşit ölçekle göster
    fig_bakim.update_layout(
        title="K Blok - Çatı Bakım ve Güvenlik Planı",
        template="plotly_white",
        height=650,
        xaxis_title="X (m)",
        yaxis_title="Y (m)",
        xaxis=dict(
            scaleanchor="y",
            scaleratio=1
        ),
        legend=dict(
            orientation="h",
            y=1.12
        ),
        margin=dict(l=40, r=30, t=100, b=40)
    )
        # Çatıya erişimin bulunduğu bölümü temsili olarak işaretle
    erisim_merkezi = kblok_cati_poligonlari[erisim_bolumu].centroid

    fig_bakim.add_trace(go.Scatter(
        x=[erisim_merkezi.x],
        y=[erisim_merkezi.y],
        mode="markers+text",
        marker=dict(size=14, color="#2563EB", symbol="circle"),
        text=["Çatı Çıkış Bölgesi"],
        textposition="top center",
        name="Çatı Çıkış Bölgesi",
        showlegend=True
    ))

    # Arka Çıkıntılar ile Ana Çatı arasındaki olası geçiş
    from shapely.ops import nearest_points

    arka_cati = kblok_cati_poligonlari["Arka Çıkıntı 21m"]
    ana_cati = kblok_cati_poligonlari["Ana Çatı"]

    nokta1, nokta2 = nearest_points(arka_cati, ana_cati)

    fig_bakim.add_trace(go.Scatter(
        x=[nokta1.x, nokta2.x],
        y=[nokta1.y, nokta2.y],
        mode="lines+markers",
        line=dict(color="#F97316", width=3, dash="dash"),
        marker=dict(size=10, color="#F97316"),
        name="Olası Geçiş - Doğrulanmadı"
    ))

    # 58. Adım - Çatılar arası yükseklik farkı kontrolü

    ana_cati_yukseklik = 15.0
    arka_cati_yukseklikleri = (18.0, 21.0)

    st.write(
        "Ana Çatı yüksekliği:",
        f"{ana_cati_yukseklik:.1f} m"
    )

    for yukseklik in arka_cati_yukseklikleri:
        fark = abs(yukseklik - ana_cati_yukseklik)

        st.write(
            f"Arka Çıkıntı ({yukseklik:.1f} m) ile "
            f"Ana Çatı arasındaki yükseklik farkı: "
            f"{fark:.1f} m"
        )

    st.plotly_chart(
        fig_bakim,
        use_container_width=True
    )

    st.caption(
        "Yeşil alanlar 0,50 m kenar boşluğu sonrası kalan bölgeleri gösterir. "
        "Bakım erişimi panel sıraları arasındaki 1,77 m boşlukla, itfaiye "
        "erişimi 1,22 m çevre yoluyla sağlanır (27. ve 29. bölümler)."
    )
    # 59. Adım - GES panel yerleşim planı

    st.subheader("9. Çatı GES Panel Yerleşim Planı")

    fig_panel = go.Figure()
    for cati_adi, poligon in kblok_cati_poligonlari.items():
        x, y = poligon.exterior.xy

        fig_panel.add_trace(go.Scatter(
            x=list(x),
            y=list(y),
            mode="lines",
            fill="toself",
            name=cati_adi
        ))

    fig_panel.update_layout(
        title="K Blok Çatı GES Panel Yerleşim Planı",
        xaxis_title="X (m)",
        yaxis_title="Y (m)",
        yaxis_scaleanchor="x",
        height=650,
        margin=dict(l=40, r=40, t=60, b=40)
    )

    st.plotly_chart(
        fig_panel,
        use_container_width=True
    )
    # 60. Adım - GES panel yerleşimi için çatı alanı

    st.subheader("10. GES Panel Yerleşim Alanı")

    panel_catisi = kblok_cati_poligonlari["Arka Çıkıntı 18m"]

    st.write(f"Çatı alanı: {panel_catisi.area:.2f} m²")
        # 61. Adım - GES panel teknik özellikleri

    st.subheader("11. GES Panel Teknik Özellikleri")

    panel_uzunluk = 1.72       # metre
    panel_genislik = 1.13      # metre
    panel_guc = 430            # Wp

    panel_alan = panel_uzunluk * panel_genislik

    st.write(f"Panel uzunluğu: {panel_uzunluk:.2f} m")
    st.write(f"Panel genişliği: {panel_genislik:.2f} m")
    st.write(f"Tek panel alanı: {panel_alan:.2f} m²")
    st.write(f"Panel gücü: {panel_guc} Wp")
        # 62. Adım - Panel yerleşimi için çatı geometrisi

    st.subheader("12. GES Panel Yerleşim Geometrisi")

    minx, miny, maxx, maxy = panel_catisi.bounds

    cati_genislik = maxx - minx
    cati_uzunluk = maxy - miny

    st.write(f"Çatının X yönündeki sınır genişliği: {cati_genislik:.2f} m")
    st.write(f"Çatının Y yönündeki sınır uzunluğu: {cati_uzunluk:.2f} m")
        # 68. Adım - Ana çatı GES alanı

    st.subheader("16. Ana Çatı GES Alanı")

    ana_cati = kblok_cati_poligonlari["Ana Çatı"]

    st.write(f"Ana çatı alanı: {ana_cati.area:.2f} m²")

    ana_minx, ana_miny, ana_maxx, ana_maxy = ana_cati.bounds

    st.write(f"X yönündeki sınır genişliği: {ana_maxx - ana_minx:.2f} m")
    st.write(f"Y yönündeki sınır uzunluğu: {ana_maxy - ana_miny:.2f} m")
        # 69. Adım - Ana çatı GES panel yerleşimi

    st.subheader("17. Ana Çatı GES Panel Yerleşimi")

    ana_panel_poligonlari = []

    ana_x = ana_minx

    # Çatı kenarlarından 50 cm boşluk
    ana_guvenli_alan = ana_cati.buffer(-0.50)

    while ana_x + panel_genislik <= ana_maxx:
        ana_y = ana_miny

        while ana_y + panel_uzunluk <= ana_maxy:

            ana_panel = box(
                ana_x,
                ana_y,
                ana_x + panel_genislik,
                ana_y + panel_uzunluk
            )

            if ana_guvenli_alan.covers(ana_panel):
                ana_panel_poligonlari.append(ana_panel)

            ana_y += panel_uzunluk + 0.02

        ana_x += panel_genislik + 0.02

    ana_panel_sayisi = len(ana_panel_poligonlari)
    ana_toplam_guc_kwp = ana_panel_sayisi * panel_guc / 1000

    st.write(f"Ana çatı panel sayısı: {ana_panel_sayisi}")
    st.write(f"Ana çatı toplam kurulu güç: {ana_toplam_guc_kwp:.2f} kWp")
        # 70. Adım - Ana çatı yatay panel yerleşimi

    st.subheader("18. Ana Çatı Panel Yönü Karşılaştırması")

    ana_yatay_paneller = []

    yatay_genislik = panel_uzunluk
    yatay_uzunluk = panel_genislik

    x = ana_minx

    while x + yatay_genislik <= ana_maxx:
        y = ana_miny

        while y + yatay_uzunluk <= ana_maxy:

            panel = box(
                x,
                y,
                x + yatay_genislik,
                y + yatay_uzunluk
            )

            if ana_guvenli_alan.covers(panel):
                ana_yatay_paneller.append(panel)

            y += yatay_uzunluk + 0.02

        x += yatay_genislik + 0.02

    ana_yatay_sayi = len(ana_yatay_paneller)
    ana_yatay_guc = ana_yatay_sayi * panel_guc / 1000

    st.write(f"Dikey yerleşim: {ana_panel_sayisi} panel")
    st.write(f"Yatay yerleşim: {ana_yatay_sayi} panel")
    st.write(f"Yatay yerleşim kurulu güç: {ana_yatay_guc:.2f} kWp")
        # 73. Adım - 75 derece döndürülmüş panel yerleşimi

    st.subheader("21. Ana Çatı 71° Panel Yerleşimi")

    from shapely.affinity import rotate

    ana_panel_75 = []

    # Güvenli çatı alanını ters yönde döndür
    donmus_cati = rotate(
        ana_guvenli_alan,
        -71,
        origin=(0, 0),
        use_radians=False
    )

    dminx, dminy, dmaxx, dmaxy = donmus_cati.bounds

    x = dminx

    while x + panel_genislik <= dmaxx:
        y = dminy

        while y + panel_uzunluk <= dmaxy:

            panel = box(
                x,
                y,
                x + panel_genislik,
                y + panel_uzunluk
            )

            if donmus_cati.covers(panel):

                panel_75 = rotate(
                    panel,
                    71,
                    origin=(0, 0),
                    use_radians=False
                )

                ana_panel_75.append(panel_75)

            y += panel_uzunluk + 0.02

        x += panel_genislik + 0.02

    ana_75_sayi = len(ana_panel_75)
    ana_75_guc = ana_75_sayi * panel_guc / 1000

    st.write(f"71° yerleşim panel sayısı: {ana_75_sayi}")
    st.write(f"Toplam kurulu güç: {ana_75_guc:.2f} kWp")
        # 74. Adım - Ana çatı 75 derece panel yerleşim görseli

    st.subheader("22. Ana Çatı 71° Panel Yerleşim Görseli")

    fig_ana_75 = go.Figure()

    # Ana çatı sınırı
    cx, cy = ana_cati.exterior.xy

    fig_ana_75.add_trace(go.Scatter(
        x=list(cx),
        y=list(cy),
        mode="lines",
        fill="toself",
        fillcolor="rgba(180,180,180,0.3)",
        line=dict(color="black", width=2),
        name="15 m Ana Çatı"
    ))

    # 75 derece döndürülmüş paneller
    for i, panel in enumerate(ana_panel_75):
        px, py = panel.exterior.xy

        fig_ana_75.add_trace(go.Scatter(
            x=list(px),
            y=list(py),
            mode="lines",
            fill="toself",
            fillcolor="rgba(30,100,220,0.8)",
            line=dict(color="white", width=0.5),
            name="Güneş Paneli",
            showlegend=(i == 0)
        ))

    fig_ana_75.update_layout(
        title=f"15 m Ana Çatı – {ana_75_sayi} Panel / {ana_75_guc:.2f} kWp",
        xaxis_title="X (m)",
        yaxis_title="Y (m)",
        yaxis_scaleanchor="x",
        height=700
    )

    st.plotly_chart(fig_ana_75, use_container_width=True)
        # 75. Adım - 18 m arka çıkıntı 75 derece panel yerleşimi

    st.subheader("23. Arka Çıkıntı 18 m – 71° Panel Yerleşimi")

    arka_18_panel_75 = []

    arka_18_guvenli_alan = panel_catisi.buffer(-0.50)

    arka_18_donmus_cati = rotate(
        arka_18_guvenli_alan,
        -71,
        origin=(0, 0),
        use_radians=False
    )

    a_minx, a_miny, a_maxx, a_maxy = arka_18_donmus_cati.bounds

    x = a_minx

    while x + panel_genislik <= a_maxx:
        y = a_miny

        while y + panel_uzunluk <= a_maxy:

            panel = box(
                x,
                y,
                x + panel_genislik,
                y + panel_uzunluk
            )

            if arka_18_donmus_cati.covers(panel):

                donmus_panel = rotate(
                    panel,
                    71,
                    origin=(0, 0),
                    use_radians=False
                )

                arka_18_panel_75.append(donmus_panel)

            y += panel_uzunluk + 0.02

        x += panel_genislik + 0.02

    arka_18_sayi = len(arka_18_panel_75)
    arka_18_guc = arka_18_sayi * panel_guc / 1000

    st.write(f"18 m çatı panel sayısı: {arka_18_sayi}")
    st.write(f"Toplam kurulu güç: {arka_18_guc:.2f} kWp")
        # 76. Adım - 18 m çatı 71° panel yerleşim görseli

    st.subheader("24. Arka Çıkıntı 18 m – 71° Panel Yerleşim Görseli")

    fig_arka_18_75 = go.Figure()

    # 18 m çatının sınırlarını çiz
    cati_x, cati_y = panel_catisi.exterior.xy

    fig_arka_18_75.add_trace(go.Scatter(
        x=list(cati_x),
        y=list(cati_y),
        mode="lines",
        fill="toself",
        fillcolor="rgba(180,180,180,0.3)",
        line=dict(color="black", width=2),
        name="18 m Çatı"
    ))

    # 71° ile yerleştirilen 18 paneli çiz
    for i, panel in enumerate(arka_18_panel_75):
        px, py = panel.exterior.xy

        fig_arka_18_75.add_trace(go.Scatter(
            x=list(px),
            y=list(py),
            mode="lines",
            fill="toself",
            fillcolor="rgba(30,100,220,0.8)",
            line=dict(color="white", width=0.5),
            name="Güneş Paneli",
            showlegend=(i == 0)
        ))

    fig_arka_18_75.update_layout(
        title=f"18 m Çatı – {arka_18_sayi} Panel / {arka_18_guc:.2f} kWp",
        xaxis_title="X (m)",
        yaxis_title="Y (m)",
        yaxis_scaleanchor="x",
        height=650,
        margin=dict(l=40, r=40, t=60, b=40)
    )

    st.plotly_chart(
        fig_arka_18_75,
        use_container_width=True
    )
        # 77. Adım - Panel yönü (azimut) ve eğim analizi - PVGIS 5.3

    st.subheader("25. Panel Yönü ve Eğim Analizi (PVGIS)")

    import requests

    @st.cache_data(show_spinner=False)
    def pvgis_yillik_uretim(lat, lon, azimut, egim):
        # PVGIS: aspect güney=0, batı=+90 / pvlib: güney=180
        cevap = requests.get(
            "https://re.jrc.ec.europa.eu/api/v5_3/PVcalc",
            params={
                "lat": lat,
                "lon": lon,
                "peakpower": 1,
                "loss": 14,
                "angle": egim,
                "aspect": azimut - 180,
                "outputformat": "json",
            },
            timeout=60,
        ).json()
        return cevap["outputs"]["totals"]["fixed"]["E_y"]

    yon_secenekleri = {
        "Güney (180°)": 180,
        "71° sıraları – GGB (199°)": 199,
        "71° sıraları – DGD (109°)": 109,
        "71° sıraları – BKB (289°)": 289,
    }

    egim_secenekleri = [0, 5, 10, 15, 20, 25, 30, 35, 40, 45]

    yon_egim_sonuclari = []

    with st.spinner("PVGIS'ten yön ve eğim verileri alınıyor..."):
        for yon_adi, azimut in yon_secenekleri.items():
            for egim in egim_secenekleri:
                yon_egim_sonuclari.append({
                    "Yön": yon_adi,
                    "Eğim (°)": egim,
                    "Yıllık Üretim (kWh/kWp)": round(
                        pvgis_yillik_uretim(enlem, boylam, azimut, egim), 1
                    ),
                })

    yon_egim_df = pd.DataFrame(yon_egim_sonuclari)

    yon_egim_tablo = yon_egim_df.pivot(
        index="Eğim (°)",
        columns="Yön",
        values="Yıllık Üretim (kWh/kWp)"
    )

    st.dataframe(yon_egim_tablo, use_container_width=True)

    fig_yon_egim = go.Figure()

    for yon_adi in yon_secenekleri:
        fig_yon_egim.add_trace(go.Scatter(
            x=yon_egim_tablo.index,
            y=yon_egim_tablo[yon_adi],
            mode="lines+markers",
            name=yon_adi
        ))

    fig_yon_egim.update_layout(
        title="Panel Yönü ve Eğimine Göre Yıllık Üretim (PVGIS 5.3, %14 kayıp)",
        xaxis_title="Panel eğimi (°)",
        yaxis_title="Yıllık üretim (kWh/kWp)",
        height=550
    )

    st.plotly_chart(fig_yon_egim, use_container_width=True)

    en_iyi_satir = yon_egim_df.loc[
        yon_egim_df["Yıllık Üretim (kWh/kWp)"].idxmax()
    ]

    st.write(
        f"Panel başına en yüksek üretim: {en_iyi_satir['Yön']}, "
        f"{en_iyi_satir['Eğim (°)']}° eğim → "
        f"{en_iyi_satir['Yıllık Üretim (kWh/kWp)']} kWh/kWp"
    )
    st.caption(
        "Bu tablo panel başına üretimi gösterir. Sıra arası gölge ve "
        "çatıya sığan panel sayısı bir sonraki adımda hesaba katılacak."
    )
        # 78. Adım - Panel yerleşim açısı taraması (0-179°, 1° adım)

    st.subheader("26. Panel Yerleşim Açısı Taraması (0°–179°, 1° Adım)")

    from shapely import wkt

    @st.cache_data(show_spinner=False)
    def yerlesim_acisi_tarama(cati_wkt, p_gen, p_uzn, aralik=0.02, kenar=0.50):
        # Her açı için: güvenli alanı -açı döndür, düz ızgara kur,
        # tamamen içeride kalan panelleri say (71° bölümündeki yöntemin aynısı)
        cati = wkt.loads(cati_wkt)
        guvenli = cati.buffer(-kenar)
        sonuc = []
        for aci in range(0, 180):
            donmus = rotate(guvenli, -aci, origin=(0, 0), use_radians=False)
            x0, y0, x1, y1 = donmus.bounds
            adet = 0
            x = x0
            while x + p_gen <= x1:
                y = y0
                while y + p_uzn <= y1:
                    if donmus.covers(box(x, y, x + p_gen, y + p_uzn)):
                        adet += 1
                    y += p_uzn + aralik
                x += p_gen + aralik
            sonuc.append(adet)
        return sonuc

    with st.spinner("Yerleşim açıları taranıyor (180 açı)..."):
        ana_tarama = yerlesim_acisi_tarama(
            kblok_cati_poligonlari["Ana Çatı"].wkt, panel_genislik, panel_uzunluk
        )
        arka_tarama = yerlesim_acisi_tarama(
            kblok_cati_poligonlari["Arka Çıkıntı 18m"].wkt, panel_genislik, panel_uzunluk
        )

    aci_tarama_df = pd.DataFrame({
        "Açı (°)": list(range(0, 180)),
        "Ana Çatı": ana_tarama,
        "Arka Çıkıntı 18m": arka_tarama,
    })
    aci_tarama_df["Toplam"] = aci_tarama_df["Ana Çatı"] + aci_tarama_df["Arka Çıkıntı 18m"]

    en_iyi_aci_satir = aci_tarama_df.loc[aci_tarama_df["Toplam"].idxmax()]

    fig_aci_tarama = go.Figure()
    for sutun in ["Ana Çatı", "Toplam"]:
        fig_aci_tarama.add_trace(go.Scatter(
            x=aci_tarama_df["Açı (°)"],
            y=aci_tarama_df[sutun],
            mode="lines",
            name=sutun
        ))
    fig_aci_tarama.add_vline(
        x=int(en_iyi_aci_satir["Açı (°)"]),
        line_dash="dash",
        annotation_text=f"En iyi: {int(en_iyi_aci_satir['Açı (°)'])}°"
    )
    fig_aci_tarama.update_layout(
        title="Yerleşim Açısına Göre Panel Sayısı (ana çatı + 18 m)",
        xaxis_title="Izgara dönüş açısı (°)",
        yaxis_title="Panel sayısı",
        height=500
    )
    st.plotly_chart(fig_aci_tarama, use_container_width=True)

    st.write(
        f"En çok panel: {int(en_iyi_aci_satir['Açı (°)'])}° → "
        f"{int(en_iyi_aci_satir['Toplam'])} panel "
        f"(ana çatı {int(en_iyi_aci_satir['Ana Çatı'])}, "
        f"18 m {int(en_iyi_aci_satir['Arka Çıkıntı 18m'])})"
    )

    st.dataframe(
        aci_tarama_df[aci_tarama_df["Açı (°)"].isin([0, 15, 30, 45, 60, 71, 75, 90])],
        hide_index=True,
        use_container_width=True
    )
        # 79. Adım - Son tasarım: 71° yerleşim, 199° yön, 35° eğim

    st.subheader("27. Son Tasarım: 71° Yerleşim, 199° Yön, 35° Eğim")

    yerlesim_acisi = 71     # 26. bölüm taraması
    panel_yonu = 199        # 71° sıralarının güneye yakın yönü (kuzey = 0°)
    panel_egimi = 35        # 25. bölüm PVGIS optimum eğimi

    # Eğik panelin zemindeki derinliği ve arka kenarının yüksekliği
    panel_derinlik = panel_genislik * math.cos(math.radians(panel_egimi))
    panel_yukseklik = panel_genislik * math.sin(math.radians(panel_egimi))

    # Sıra arası boşluk: 21 Aralık, güneş saati 10:00-14:00 arası gölge olmasın
    kis_deklinasyon = -23.45
    sira_boslugu = 0.0

    for kis_saati in [10, 11, 12, 13, 14]:
        kis_omega = saat_acisi_hesapla(kis_saati)
        kis_zenit = zenit_acisi_hesapla(enlem, kis_deklinasyon, kis_omega)
        kis_yukseklik = 90 - kis_zenit
        kis_azimut = gunes_azimutu_hesapla(
            enlem, kis_deklinasyon, kis_omega, kis_zenit
        ) + 180  # güney=0 → kuzey=0

        golge_boyu = panel_yukseklik / math.tan(math.radians(kis_yukseklik))

        sira_boslugu = max(
            sira_boslugu,
            golge_boyu * math.cos(math.radians(kis_azimut - panel_yonu))
        )

    sira_adimi = panel_derinlik + sira_boslugu

    st.write(f"Panelin zemindeki derinliği: {panel_derinlik:.2f} m")
    st.write(f"Arka kenar yüksekliği: {panel_yukseklik:.2f} m")
    st.write(f"Gerekli sıra arası boşluk: {sira_boslugu:.2f} m")
    st.write(f"Sıra adımı (derinlik + boşluk): {sira_adimi:.2f} m")

    # 71° ızgara, 35° eğimli panellerle yerleşim
    def egimli_panel_yerlestir(guvenli_alan, adim_sayisi=10):
        # Izgara başlangıcı kaydırılarak en çok panel sığan yerleşim seçilir
        donmus = rotate(guvenli_alan, -yerlesim_acisi, origin=(0, 0), use_radians=False)
        x0, y0, x1, y1 = donmus.bounds
        en_iyi = []
        for i in range(adim_sayisi):
            for j in range(adim_sayisi):
                paneller = []
                x = x0 + i * sira_adimi / adim_sayisi
                while x + panel_derinlik <= x1:
                    y = y0 + j * (panel_uzunluk + 0.02) / adim_sayisi
                    while y + panel_uzunluk <= y1:
                        aday = box(x, y, x + panel_derinlik, y + panel_uzunluk)
                        if donmus.covers(aday):
                            paneller.append(aday)
                        y += panel_uzunluk + 0.02
                    x += sira_adimi
                if len(paneller) > len(en_iyi):
                    en_iyi = paneller
        return [
            rotate(p, yerlesim_acisi, origin=(0, 0), use_radians=False)
            for p in en_iyi
        ]
        # İtfaiye çevre yolu: IFC 2021 Bölüm 1205.3.1
    # Bina eksenleri 76 m'den kısa olduğu için 4 ft = 1,22 m
    itfaiye_payi = 1.22
    ana_itfaiye_alani = ana_cati.buffer(-itfaiye_payi)
    arka_itfaiye_alani = panel_catisi.buffer(-itfaiye_payi)

    ana_egimli_paneller = egimli_panel_yerlestir(ana_itfaiye_alani)
    arka_egimli_paneller = egimli_panel_yerlestir(arka_itfaiye_alani)
    on2_egimli_paneller = egimli_panel_yerlestir(
    kblok_cati_poligonlari["Ön Alçak Kademe 2"].buffer(-itfaiye_payi)
    )
    on1_egimli_paneller = egimli_panel_yerlestir(
    kblok_cati_poligonlari["Ön Alçak Kademe 1"].buffer(-itfaiye_payi)
    )

    # Yıllık üretim: PVGIS (199° yön, 35° eğim, %14 kayıp)
    ozgul_uretim = pvgis_yillik_uretim(enlem, boylam, panel_yonu, panel_egimi)

    son_tasarim = []
    for bolum_adi, paneller in [
        ("Ana Çatı (15 m)", ana_egimli_paneller),
        ("Arka Çıkıntı 18m", arka_egimli_paneller),
        ("Ön Alçak Kademe 2 (3 m)", on2_egimli_paneller),
        ("Ön Alçak Kademe 1 (6 m)", on1_egimli_paneller),
    ]:
        adet = len(paneller)
        kwp = adet * panel_guc / 1000
        son_tasarim.append({
            "Çatı Bölümü": bolum_adi,
            "Panel Sayısı": adet,
            "Kurulu Güç (kWp)": round(kwp, 2),
            "Yıllık Üretim (kWh)": round(kwp * ozgul_uretim, 0),
        })

    son_tasarim_df = pd.DataFrame(son_tasarim)
    son_tasarim_df.loc[len(son_tasarim_df)] = {
        "Çatı Bölümü": "TOPLAM",
        "Panel Sayısı": son_tasarim_df["Panel Sayısı"].sum(),
        "Kurulu Güç (kWp)": round(son_tasarim_df["Kurulu Güç (kWp)"].sum(), 2),
        "Yıllık Üretim (kWh)": son_tasarim_df["Yıllık Üretim (kWh)"].sum(),
    }

    st.dataframe(son_tasarim_df, hide_index=True, use_container_width=True)

    st.caption(
        f"Özgül üretim {ozgul_uretim:.1f} kWh/kWp (PVGIS 5.3, {panel_yonu}° yön, "
        f"{panel_egimi}° eğim, %14 kayıp). Sıra boşluğu 21 Aralık 10:00-14:00 "
        "güneş saati gölgesiz olacak şekilde hesaplanmıştır. Çatı çevresinde "
        "1,22 m itfaiye yolu bırakılmıştır (IFC 2021, Bölüm 1205.3.1). "
        "Gölge etkisi 28. bölümde hesaplanmıştır."
    )

    # Son tasarım görseli
    fig_son = go.Figure()

    for cati in [ana_cati, panel_catisi, kblok_cati_poligonlari["Ön Alçak Kademe 2"],
                 kblok_cati_poligonlari["Ön Alçak Kademe 1"]]:
        sx, sy = cati.exterior.xy
        fig_son.add_trace(go.Scatter(
            x=list(sx), y=list(sy), mode="lines", fill="toself",
            fillcolor="rgba(180,180,180,0.3)",
            line=dict(color="black", width=2), showlegend=False
        ))

    for i, panel in enumerate(ana_egimli_paneller + arka_egimli_paneller
                              + on2_egimli_paneller + on1_egimli_paneller):
        px, py = panel.exterior.xy
        fig_son.add_trace(go.Scatter(
            x=list(px), y=list(py), mode="lines", fill="toself",
            fillcolor="rgba(30,100,220,0.8)",
            line=dict(color="white", width=0.5),
            name="35° eğimli panel (zemin izi)", showlegend=(i == 0)
        ))

    fig_son.update_layout(
        title=f"Son Tasarım – {int(son_tasarim_df['Panel Sayısı'].iloc[-1])} Panel / "
              f"{son_tasarim_df['Kurulu Güç (kWp)'].iloc[-1]:.2f} kWp",
        xaxis_title="X (m)", yaxis_title="Y (m)",
        yaxis_scaleanchor="x", height=700
    )

    # 80. Adım - Ölçü çizgileri: kenar payı sınırı, panel derinliği, sıra boşluğu
    for guvenli in [ana_itfaiye_alani, arka_itfaiye_alani,
                    kblok_cati_poligonlari["Ön Alçak Kademe 2"].buffer(-itfaiye_payi),
                    kblok_cati_poligonlari["Ön Alçak Kademe 1"].buffer(-itfaiye_payi)]:
        gx, gy = guvenli.exterior.xy
        fig_son.add_trace(go.Scatter(
            x=list(gx), y=list(gy), mode="lines",
            line=dict(color="#16A34A", width=1.5, dash="dash"),
            name="1,22 m itfaiye yolu sınırı",
            showlegend=(guvenli is ana_itfaiye_alani)
        ))

    # Ana çatıda ortadaki iki komşu sıra arasına ölçü çizgisi
    duz_paneller = [
        rotate(p, -yerlesim_acisi, origin=(0, 0), use_radians=False)
        for p in ana_egimli_paneller
    ]
    sira_x = sorted({round(p.bounds[0], 3) for p in duz_paneller})
    k = len(sira_x) // 2 - 1
    on_sira = [p for p in duz_paneller if round(p.bounds[0], 3) == sira_x[k]]
    ornek = on_sira[len(on_sira) // 2]
    y_orta = (ornek.bounds[1] + ornek.bounds[3]) / 2

    olcu_cizgileri = [
        (ornek.bounds[0], ornek.bounds[2], f"{panel_derinlik:.2f} m panel", "#1D4ED8"),
        (ornek.bounds[2], sira_x[k + 1], f"{sira_boslugu:.2f} m boşluk", "#DC2626"),
    ]

    for x_bas, x_son, etiket, renk in olcu_cizgileri:
        cizgi = rotate(
            LineString([(x_bas, y_orta), (x_son, y_orta)]),
            yerlesim_acisi, origin=(0, 0), use_radians=False
        )
        lx, ly = cizgi.xy
        fig_son.add_trace(go.Scatter(
            x=list(lx), y=list(ly), mode="lines+markers",
            line=dict(color=renk, width=3),
            marker=dict(size=6, color=renk),
            showlegend=False
        ))
        orta = cizgi.interpolate(0.5, normalized=True)
        fig_son.add_annotation(
            x=orta.x, y=orta.y, text=etiket,
            showarrow=True, arrowhead=0, ax=(70 if renk == "#DC2626" else -70), ay=(-55 if renk == "#DC2626" else 55),
            font=dict(size=13, color=renk), bgcolor="white"
        )

    st.plotly_chart(fig_son, use_container_width=True)
        # 82. Adım - Komşu bina ve K Blok'un kendi gölgesinin PV üretimine etkisi
    st.subheader("28. Gölgenin PV Üretimine Etkisi (12 Temsili Gün)")

    @st.cache_data(show_spinner=False)
    def pvgis_saatlik_poa(lat, lon, egim, azimut, yil):
        veri, _ = get_pvgis_hourly(
            latitude=lat, longitude=lon, start=yil, end=yil,
            components=True, surface_tilt=egim, surface_azimuth=azimut
        )
        veri.index = veri.index.tz_convert("Europe/Istanbul")
        return veri

    poa = pvgis_saatlik_poa(enlem, boylam, panel_egimi, panel_yonu, 2023)

    gun_sayilari = {1: 31, 2: 28, 3: 31, 4: 30, 5: 31, 6: 30,
                    7: 31, 8: 31, 9: 30, 10: 31, 11: 30, 12: 31}

    tum_engeller = {**kendi_golge_engelleri, **komsu_geometrileri}

    # Her panelin orta noktası: çatı yüksekliği + panel yüksekliğinin yarısı
    panel_noktalari = (
        [(p.centroid.x, p.centroid.y, 15.0 + panel_yukseklik / 2)
         for p in ana_egimli_paneller]
        + [(p.centroid.x, p.centroid.y, 18.0 + panel_yukseklik / 2)
           for p in arka_egimli_paneller]
                   + [(p.centroid.x, p.centroid.y, 3.0 + panel_yukseklik / 2)
           for p in on2_egimli_paneller]
                   + [(p.centroid.x, p.centroid.y, 6.0 + panel_yukseklik / 2)
           for p in on1_egimli_paneller]
    )

    toplam_isinim = 0.0
    kayip_isinim = 0.0
    aylik_golge = []

    with st.spinner("Gölge etkisi hesaplanıyor (12 temsili gün, tüm paneller)..."):
        for ay, gun_sayisi in gun_sayilari.items():
            gun_verisi = poa[(poa.index.month == ay) & (poa.index.day == 21)]
            ay_toplam = 0.0
            ay_kayip = 0.0

            for zaman, satir in gun_verisi.iterrows():
                dogrudan = float(satir["poa_direct"])
                toplam = (dogrudan + float(satir["poa_sky_diffuse"])
                          + float(satir["poa_ground_diffuse"]))
                if toplam <= 0:
                    continue

                g_tarih = zaman.date()
                g_delta = deklinasyon_hesapla(g_tarih)
                g_omega = saat_acisi_hesapla(
                    gunes_zamani_hesapla(g_tarih, zaman.hour, boylam, zaman.minute)
                )
                g_zenit = zenit_acisi_hesapla(enlem, g_delta, g_omega)
                g_alfa = 90 - g_zenit
                g_azimut = gunes_azimutu_hesapla(enlem, g_delta, g_omega, g_zenit)

                if g_alfa > 0 and g_azimut is not None and dogrudan > 0:
                    golgeli_oran = sum(
                        nokta_golgede_mi(x, y, z, g_alfa, g_azimut, tum_engeller)
                        for x, y, z in panel_noktalari
                    ) / len(panel_noktalari)
                else:
                    golgeli_oran = 0.0

                ay_toplam += toplam
                ay_kayip += dogrudan * golgeli_oran

            aylik_golge.append({
                "Temsili Gün": f"21.{ay:02d}.2023",
                "Gölge Kaybı (%)": round(100 * ay_kayip / ay_toplam, 2) if ay_toplam else 0.0,
            })
            toplam_isinim += ay_toplam * gun_sayisi
            kayip_isinim += ay_kayip * gun_sayisi

    yillik_golge_kaybi = 100 * kayip_isinim / toplam_isinim
    golgesiz_uretim = float(son_tasarim_df["Yıllık Üretim (kWh)"].iloc[-1])
    golgeli_uretim = golgesiz_uretim * (1 - yillik_golge_kaybi / 100)

    st.dataframe(pd.DataFrame(aylik_golge), hide_index=True, use_container_width=True)

    g1, g2, g3 = st.columns(3)
    g1.metric("Gölgesiz yıllık üretim", f"{golgesiz_uretim:,.0f} kWh")
    g2.metric("Yıllık gölge kaybı", f"%{yillik_golge_kaybi:.2f}")
    g3.metric("Gölgeli yıllık üretim", f"{golgeli_uretim:,.0f} kWh")

    st.caption(
        "Işınım: PVGIS 5.3 saatlik verisi (2023, 35° eğim, 199° yön). "
        "Güneş açıları 1. kademedeki kendi formüllerle hesaplanmıştır. "
        "Engeller: 5 komşu bina ve K Blok'un kendi bölümleri (18 m, 21 m). "
        "Gölgede kalan panelin doğrudan ışınımı kayıp sayılmış, yayılı ışınım "
        "korunmuştur. Her ayın 21'i o ayı temsil eder."
    )
        # 83. Adım - İtfaiye yolunun panel yerleşimine etkisi
    st.subheader("29. İtfaiye Yolunun Panel Yerleşimine Etkisi")

    # Karşılaştırma: aynı yöntemle, itfaiye yolu olmadan (yalnızca 0,50 m kenar payı)
    ana_itfaiyesiz = egimli_panel_yerlestir(ana_cati.buffer(-0.50))
    arka_itfaiyesiz = egimli_panel_yerlestir(panel_catisi.buffer(-0.50))
    on2_itfaiyesiz = egimli_panel_yerlestir(
        kblok_cati_poligonlari["Ön Alçak Kademe 2"].buffer(-0.50)
    )
    on1_itfaiyesiz = egimli_panel_yerlestir(
        kblok_cati_poligonlari["Ön Alçak Kademe 1"].buffer(-0.50)
    )

    itfaiye_tablo = []
    for senaryo, pay, adet in [
        ("İtfaiye yolu yok", 0.50,
         len(ana_itfaiyesiz) + len(arka_itfaiyesiz)
         + len(on2_itfaiyesiz) + len(on1_itfaiyesiz)),
        ("İtfaiye yolu var", itfaiye_payi,
         len(ana_egimli_paneller) + len(arka_egimli_paneller)
         + len(on2_egimli_paneller) + len(on1_egimli_paneller)),
    ]:
        kwp = adet * panel_guc / 1000
        itfaiye_tablo.append({
            "Senaryo": senaryo,
            "Kenar Payı (m)": pay,
            "Panel Sayısı": adet,
            "Kurulu Güç (kWp)": round(kwp, 2),
            "Yıllık Üretim (kWh)": round(kwp * ozgul_uretim),
        })

    itfaiye_df = pd.DataFrame(itfaiye_tablo)
    st.dataframe(itfaiye_df, hide_index=True, use_container_width=True)

    fark_panel = itfaiye_df["Panel Sayısı"].iloc[0] - itfaiye_df["Panel Sayısı"].iloc[1]
    fark_yuzde = 100 * fark_panel / itfaiye_df["Panel Sayısı"].iloc[0]

    st.write(
        f"İtfaiye yolu {fark_panel} panel kaybına yol açar "
        f"(kurulu gücün %{fark_yuzde:.0f}'i)."
    )
    st.caption(
        "Her iki senaryo da aynı yöntemle (71° yerleşim, 35° eğim, 1,77 m sıra "
        "boşluğu, ızgara kaydırma) hesaplanmıştır. Üretim değerleri gölgesizdir."
    )
        # 84. Adım - Ön kademelerin teorik panel kapasitesi
    st.subheader("30. Ön Kademeler – Teorik Panel Kapasitesi")

    on_kademe_tablo = []
    for bolum_adi, gerekce in [
        ("Ön Alçak Kademe 1", "Tasarıma dahil: lamelli gölgeliğin etkisi ihmal edildi (varsayım)"),
        ("Ön Alçak Kademe 2", "Tasarıma dahil: klima üniteleri köşede, az yer kaplıyor"),
    ]:
        poligon = kblok_cati_poligonlari[bolum_adi]
        paneller = egimli_panel_yerlestir(poligon.buffer(-itfaiye_payi))
        kwp = len(paneller) * panel_guc / 1000
        on_kademe_tablo.append({
            "Çatı Bölümü": bolum_adi,
            "Alan (m²)": round(poligon.area, 2),
            "Teorik Panel Sayısı": len(paneller),
            "Kurulu Güç (kWp)": round(kwp, 2),
            "Teorik Üretim (kWh)": round(kwp * ozgul_uretim),
            "Durum": gerekce,
        })

    st.dataframe(pd.DataFrame(on_kademe_tablo), hide_index=True, use_container_width=True)

    st.caption(
        "Kapasite son tasarımla aynı yöntemle (71° yerleşim, 35° eğim, "
        "1,77 m sıra boşluğu, 1,22 m itfaiye yolu) hesaplanmıştır ve her iki "
        "bölüm de son tasarıma (27. bölüm) dahil edilmiştir. Varsayım: Ön Kademe "
        "1'deki lamelli metal gölgeliğin geometrisi bilinmediğinden gölge etkisi "
        "ihmal edilmiştir; lamel gölgesi seri bağlı hücrelerde üretimi orantısız "
        "düşürebileceğinden bu bölümün gerçek üretimi hesaplanandan düşük olabilir. "
        "Ön Kademe 2'deki klima üniteleri köşede küçük bir alan kaplamaktadır."
    )
    with kademe5:
        st.markdown("### ⚡ K Blok - nSEB Analizi")

        # 85. Adım - nSEB 1: Isıtma derece-gün (PVGIS TMY, 18 °C taban)
        st.subheader("1. Isıtma Derece-Gün (18 °C Taban)")

        @st.cache_data(show_spinner=False)
        def pvgis_tmy_sicaklik(lat, lon):
            sonuc = pvlib.iotools.get_pvgis_tmy(lat, lon, map_variables=True)
            sicaklik = sonuc[0]["temp_air"]
            sicaklik.index = sicaklik.index.tz_convert("Europe/Istanbul")
            return sicaklik

        dg_taban = 18.0   # Ders notu: her gün için 18 °C ile günlük ortalama farkı

        tmy_sicaklik = pvgis_tmy_sicaklik(enlem, boylam)
        gunluk_ortalama = tmy_sicaklik.groupby(
            [tmy_sicaklik.index.month, tmy_sicaklik.index.day]
        ).mean()
        gunluk_dg = (dg_taban - gunluk_ortalama).clip(lower=0)
        aylik_dg = gunluk_dg.groupby(level=0).sum()
        aylik_sicaklik = gunluk_ortalama.groupby(level=0).mean()

        # Kontrol: TS 825:2008 Ek B, 2. bölge aylık ortalama dış sıcaklıklar
        ts825_sicaklik = {1: 2.9, 2: 4.4, 3: 7.3, 4: 12.8, 5: 18.0, 6: 22.5,
                          7: 24.9, 8: 24.3, 9: 19.9, 10: 14.1, 11: 8.5, 12: 3.8}

        dg_tablo = pd.DataFrame({
            "Ay": list(range(1, 13)),
            "PVGIS Ort. Sıcaklık (°C)": [round(aylik_sicaklik[ay], 1) for ay in range(1, 13)],
            "PVGIS Derece-Gün": [round(aylik_dg[ay]) for ay in range(1, 13)],
            "TS 825 2. Bölge Derece-Gün": [
                round(max(0.0, dg_taban - ts825_sicaklik[ay]) * gun_sayilari[ay])
                for ay in range(1, 13)
            ],
        })

        yillik_dg = float(aylik_dg.sum())
        ts825_yillik_dg = float(dg_tablo["TS 825 2. Bölge Derece-Gün"].sum())

        st.dataframe(dg_tablo, hide_index=True, use_container_width=True)

        d1, d2 = st.columns(2)
        d1.metric("K Blok yıllık derece-gün (PVGIS TMY)", f"{yillik_dg:,.0f} K·gün")
        d2.metric("TS 825 2. bölge (kontrol)", f"{ts825_yillik_dg:,.0f} K·gün")

        st.caption(
            "Derece-gün: her gün için 18 °C ile günlük ortalama dış sıcaklık farkı, "
            "pozitifse toplanır. Sıcaklık: PVGIS 5.3 tipik meteorolojik yıl (TMY), "
            "K Blok koordinatı. Kontrol değeri TS 825:2008 Ek B 2. bölge aylık "
            "ortalamalarıyla hesaplanmıştır; bu bölge İstanbul'dan soğuk illeri de içerir."
        )
        # 86. Adım - nSEB 2: Isı kayıp katsayısı H (eski ve yenilenmiş kabuk)
        st.subheader("2. Isı Kayıp Katsayısı H – Eski ve Yenilenmiş Kabuk")

        # Cam oranları 3. kademe ile aynı (fotoğraflardan tahmin)
        nseb_cam_oranlari = {"Kuzeydoğu": 0.20, "Güneydoğu": 0.25,
                            "Güneybatı": 0.60, "Kuzeybatı": 0.20}

        cephe_brut = {}
        for yuzey in on_cephe_yuzeyleri:
            cephe = kblok_cephe_kenarlari[yuzey["kenar_no"] - 1]["cephe_yonu"]
            cephe_brut[cephe] = cephe_brut.get(cephe, 0.0) + yuzey["alan"]

        pencere_alani = sum(cephe_brut[c] * nseb_cam_oranlari[c] for c in cephe_brut)
        duvar_alani = sum(cephe_brut.values()) - pencere_alani
        cati_alani = sum(p.area for p in kblok_cati_poligonlari.values())
        doseme_alani = cati_alani
        bina_hacmi = sum(
            kblok_cati_poligonlari[ad].area * kblok_cati_yukseklikleri[ad]
            for ad in kblok_cati_poligonlari
        )
        hava_degisim = 0.8   # TS 825:2008 Madde 2.2.1.1.2, doğal havalandırma

        # Eski: TS 825:2008 2. bölge  /  Yenilenmiş: TS 825:2024 İstanbul (İZODER)
        u_eski = {"Duvar": 0.60, "Çatı": 0.40, "Döşeme": 0.60, "Pencere": 2.4}
        u_yeni = {"Duvar": 0.40, "Çatı": 0.30, "Döşeme": 0.35, "Pencere": 1.8}
        alanlar = {"Duvar": duvar_alani, "Çatı": cati_alani,
                "Döşeme": doseme_alani, "Pencere": pencere_alani}

        h_satirlar = []
        for eleman, alan in alanlar.items():
            h_satirlar.append({
                "Eleman": eleman,
                "Alan (m²)": round(alan, 1),
                "U eski (W/m²K)": u_eski[eleman],
                "U yenilenmiş (W/m²K)": u_yeni[eleman],
                "UA eski (W/K)": round(u_eski[eleman] * alan, 1),
                "UA yenilenmiş (W/K)": round(u_yeni[eleman] * alan, 1),
            })

        h_hava = 0.33 * hava_degisim * bina_hacmi
        h_satirlar.append({
            "Eleman": "Havalandırma (0,33·n·V)",
            "Alan (m²)": None, "U eski (W/m²K)": None, "U yenilenmiş (W/m²K)": None,
            "UA eski (W/K)": round(h_hava, 1),
            "UA yenilenmiş (W/K)": round(h_hava, 1),
        })

        h_df = pd.DataFrame(h_satirlar)
        st.dataframe(h_df, hide_index=True, use_container_width=True)

        h_eski = float(h_df["UA eski (W/K)"].sum())
        h_yeni = float(h_df["UA yenilenmiş (W/K)"].sum())
        q_eski = h_eski * yillik_dg * 24 / 1000    # kWh/yıl
        q_yeni = h_yeni * yillik_dg * 24 / 1000

        h1, h2, h3 = st.columns(3)
        h1.metric("H eski", f"{h_eski:,.0f} W/K")
        h2.metric("H yenilenmiş", f"{h_yeni:,.0f} W/K", f"%{100 * (h_yeni - h_eski) / h_eski:.1f}")
        h3.metric("Bina hacmi", f"{bina_hacmi:,.0f} m³")

        q1, q2 = st.columns(2)
        q1.metric("Yıllık ısı ihtiyacı – eski", f"{q_eski:,.0f} kWh")
        q2.metric("Yıllık ısı ihtiyacı – yenilenmiş", f"{q_yeni:,.0f} kWh",
                f"{q_yeni - q_eski:,.0f} kWh")

        st.caption(
            "H = Σ(U·A) + 0,33·n·V ve Q = H·DG·24 (ders notu). Eski kabuk: TS 825:2008 "
            "2. bölge tavsiye U değerleri (varsayım, yapım yılı bilinmiyor). Yenilenmiş: "
            "TS 825:2024 İstanbul tavsiye değerleri (İZODER). n = 0,8 1/h (TS 825:2008). "
            "Pencere alanları 3. kademedeki cam oranlarından; V brüt hacimdir. "
            "Güneş ve iç kazançlar düşülmemiştir (üst sınır)."
        )
                # 87. Adım - nSEB 3: Kalan ihtiyacın çatı PV ile karşılanması
        st.subheader("3. Kalan Isı İhtiyacının Çatı PV ile Karşılanması")

        # Isı pompası: AB Komisyonu 2013/114/EU, hava-su, ortalama iklim, muhafazakâr varsayılan SPF
        isi_pompasi_spf = 2.6

        pv_uretim = float(golgeli_uretim)   # 28. bölüm: 71 panel, gölgeli yıllık üretim

        karsilama_tablo = []
        for durum, q_isi in [("Eski kabuk", q_eski), ("Yenilenmiş kabuk", q_yeni)]:
            elektrik = q_isi / isi_pompasi_spf
            karsilama_tablo.append({
                "Durum": durum,
                "Isı ihtiyacı (kWh/yıl)": round(q_isi),
                "Isı pompası elektriği (kWh/yıl)": round(elektrik),
                "Çatı PV üretimi (kWh/yıl)": round(pv_uretim),
                "PV karşılama oranı (%)": round(100 * pv_uretim / elektrik, 1),
            })

        karsilama_df = pd.DataFrame(karsilama_tablo)
        st.dataframe(karsilama_df, hide_index=True, use_container_width=True)

        k1, k2 = st.columns(2)
        k1.metric("PV karşılama – eski kabuk",
                  f"%{karsilama_df['PV karşılama oranı (%)'].iloc[0]:.1f}")
        k2.metric("PV karşılama – yenilenmiş kabuk",
                  f"%{karsilama_df['PV karşılama oranı (%)'].iloc[1]:.1f}")

        st.caption(
            "Isıtma hava-su ısı pompasıyla yapıldığı varsayılmıştır; SPF = 2,6 "
            "(AB Komisyonu Kararı 2013/114/EU, ortalama iklim, muhafazakâr varsayılan "
            "değer). PV üretimi 28. bölümdeki gölgeli yıllık değerdir. Karşılama yıllık "
            "toplam üzerinden hesaplanmıştır; PV en çok yazın, ısıtma en çok kışın "
            "gerektiği için anlık değil yıllık denge söz konusudur."
        )
                # 88. Adım - nSEB 4: CO2 emisyonu ve geri ödeme
        st.subheader("4. CO₂ Emisyonu ve Geri Ödeme")

        emisyon_faktoru = 0.474   # tCO2/MWh, ETKB 2022, dağıtım hattından bağlı tüketim noktası
        elektrik_fiyati = (345.4688 + 247.9368) / 100   # TL/kWh, EPDK 4 Nisan 2026, AG kamu, vergiler hariç
        pv_birim_maliyet_usd = 779   # USD/kW, IRENA 2024 Avrupa ortalaması (şebeke ölçekli)
        usd_tl = 50.68               # TL/USD, Kasım 2026 sonu

        elektrik_eski = q_eski / isi_pompasi_spf
        elektrik_yeni = q_yeni / isi_pompasi_spf

        senaryolar = [
            ("Eski kabuk, PV yok", elektrik_eski),
            ("Yenilenmiş kabuk, PV yok", elektrik_yeni),
            ("Yenilenmiş kabuk + çatı PV", max(0.0, elektrik_yeni - pv_uretim)),
        ]

        co2_tablo = []
        for senaryo, net_elektrik in senaryolar:
            co2_tablo.append({
                "Senaryo": senaryo,
                "Şebekeden net elektrik (kWh/yıl)": round(net_elektrik),
                "CO₂ (ton/yıl)": round(net_elektrik * emisyon_faktoru / 1000, 1),
                "Elektrik gideri (TL/yıl)": round(net_elektrik * elektrik_fiyati),
            })

        co2_df = pd.DataFrame(co2_tablo)
        st.dataframe(co2_df, hide_index=True, use_container_width=True)

        pv_kwp = float(son_tasarim_df["Kurulu Güç (kWp)"].iloc[-1])
        pv_yatirim = pv_kwp * pv_birim_maliyet_usd * usd_tl
        pv_yillik_tasarruf = pv_uretim * elektrik_fiyati
        pv_geri_odeme = pv_yatirim / pv_yillik_tasarruf
        pv_onlenen_co2 = pv_uretim * emisyon_faktoru / 1000

        g1, g2, g3, g4 = st.columns(4)
        g1.metric("PV yatırımı", f"{pv_yatirim:,.0f} TL")
        g2.metric("PV yıllık tasarruf", f"{pv_yillik_tasarruf:,.0f} TL")
        g3.metric("PV geri ödeme", f"{pv_geri_odeme:.1f} yıl")
        g4.metric("PV ile önlenen CO₂", f"{pv_onlenen_co2:.1f} ton/yıl")

        st.caption(
            "Emisyon faktörü 0,474 tCO₂/MWh (ETKB, 2022, dağıtım hattından bağlı tüketim "
            "noktası). Elektrik fiyatı 5,93 TL/kWh (EPDK 4 Nisan 2026, AG tek terim kamu ve "
            "özel hizmetler, enerji + dağıtım, vergiler hariç). PV maliyeti 779 USD/kW (IRENA 2024 "
            "Avrupa ortalaması, şebeke ölçekli); çatı sistemleri genelde daha pahalı olduğundan "
            "geri ödeme süresi alt sınırdır. Kur 50,68 TL/USD. Isıtma ısı pompasıyla (SPF 2,6)."
        )
                # 89. Adım - nSEB 5: BEP Yönetmeliği Madde 23'e göre değerlendirme
        st.subheader("5. nSEB Değerlendirmesi (BEP Yönetmeliği Madde 23)")

        yenilenebilir_esik = 10.0   # %, BEP Yönetmeliği Madde 23
        kat_yuksekligi = 3.0        # m, kat sayımı varsayımı

        kullanim_alani = sum(
            kblok_cati_poligonlari[ad].area
            * round(kblok_cati_yukseklikleri[ad] / kat_yuksekligi)
            for ad in kblok_cati_poligonlari
        )

        nseb_tablo = []
        for durum, elektrik in [("Eski kabuk", elektrik_eski),
                                ("Yenilenmiş kabuk", elektrik_yeni)]:
            yenilenebilir_pay = 100 * min(pv_uretim, elektrik) / elektrik
            nseb_tablo.append({
                "Durum": durum,
                "Isıtma elektriği (kWh/m²·yıl)": round(elektrik / kullanim_alani, 1),
                "PV sonrası net (kWh/m²·yıl)": round(max(0.0, elektrik - pv_uretim) / kullanim_alani, 1),
                "Yenilenebilir payı (%)": round(yenilenebilir_pay, 1),
                "%10 şartı": "Sağlanıyor" if yenilenebilir_pay >= yenilenebilir_esik else "Sağlanmıyor",
            })

        nseb_df = pd.DataFrame(nseb_tablo)
        st.dataframe(nseb_df, hide_index=True, use_container_width=True)

        n1, n2 = st.columns(2)
        n1.metric("Tahmini kullanım alanı", f"{kullanim_alani:,.0f} m²")
        n2.metric("Yenilenebilir payı (yenilenmiş kabuk)",
                  f"%{nseb_df['Yenilenebilir payı (%)'].iloc[1]:.1f}",
                  f"Şart: %{yenilenebilir_esik:.0f}")

        st.caption(
            "BEP Yönetmeliği Madde 23: NSEB için Enerji Kimlik Belgesi sınıfı B veya daha iyi "
            "olmalı ve birincil enerji ihtiyacının en az %10'u yenilenebilir kaynaklardan "
            "karşılanmalıdır. Bu çalışmada yalnızca ısıtma elektriği dikkate alınmıştır; "
            "aydınlatma, soğutma, sıcak su ve cihaz tüketimleri dahil değildir. Tüm enerji "
            "elektrik olduğundan birincil enerji katsayısı oranı değiştirmez. EKB sınıfı "
            "resmî BEP-TR hesabı gerektirdiğinden belirlenmemiştir. Kullanım alanı, kat "
            "yüksekliği 3 m varsayımıyla çatı alanı × kat sayısıdır."
        )
                        