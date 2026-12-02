package android.net

import android.os.Parcel

/** A real Uri in a JVM test, where the stub's Uri.parse is null (Uri's constructor is package-private). Text only. */
class TestUri(private val text: String) : Uri() {
    override fun isHierarchical() = true
    override fun isRelative() = false
    override fun getScheme(): String = text.substringBefore(":")
    override fun getSchemeSpecificPart(): String = text.substringAfter(":")
    override fun getEncodedSchemeSpecificPart(): String = text.substringAfter(":")
    override fun getAuthority(): String = ""
    override fun getEncodedAuthority(): String = ""
    override fun getUserInfo(): String = ""
    override fun getEncodedUserInfo(): String = ""
    override fun getHost(): String = ""
    override fun getPort() = -1
    override fun getPath(): String = text.substringAfter("://").substringAfter("/", "")
    override fun getEncodedPath(): String = path
    override fun getQuery(): String = ""
    override fun getEncodedQuery(): String = ""
    override fun getFragment(): String = ""
    override fun getEncodedFragment(): String = ""
    override fun getPathSegments(): List<String> = path.split("/").filter { it.isNotEmpty() }
    override fun getLastPathSegment(): String = text.substringAfterLast("/")
    override fun toString() = text
    override fun buildUpon(): Builder = Builder()
    override fun writeToParcel(dest: Parcel, flags: Int) = Unit
    override fun describeContents() = 0
}
