package com.msllara07.streamflixpro.network

import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory

/**
 * Cliente Retrofit único para el servicio de fingerprinting (skip intro/créditos).
 *
 * IMPORTANTE: reemplazá BASE_URL por la URL real de tu fingerprint-service.
 *
 * - Si lo desplegaste en Render (ver README del backend): la URL pública
 *   que te da Render, ej. "https://streamflix-intro-skip.onrender.com/"
 * - Si estás probando en el emulador de Android Studio contra un servicio
 *   corriendo en tu misma PC: "http://10.0.2.2:5000/" (10.0.2.2 es cómo
 *   el emulador ve tu localhost).
 * - Si probás en un celular físico en la misma red WiFi que tu PC, usá la
 *   IP local de tu PC, ej: "http://192.168.1.50:5000/".
 */
object IntroSkipNetwork {

    private const val BASE_URL = "https://TU-SERVICIO.onrender.com/"

    val api: IntroSkipApi by lazy {
        Retrofit.Builder()
            .baseUrl(BASE_URL)
            .addConverterFactory(GsonConverterFactory.create())
            .build()
            .create(IntroSkipApi::class.java)
    }
}
