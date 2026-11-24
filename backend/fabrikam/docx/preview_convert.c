#define _GNU_SOURCE
#include <stdbool.h>
#include <unistd.h>
#include <LibreOfficeKit/LibreOfficeKitInit.h>

int main(int argc, char **argv) {
    if (argc != 2)
        return 1;
    LibreOfficeKit *office = lok_init_2("/usr/lib/libreoffice/program", argv[1]);
    if (!office)
        return 1;
    LibreOfficeKitDocument *document = office->pClass->documentLoad(office, "template.docx");
    int saved = 0;
    if (document) {
        saved = document->pClass->saveAs(
            document, "template.pdf", "pdf",
            "{\"ExportBookmarksToPDFDestination\":{\"type\":\"boolean\",\"value\":\"true\"},\"ExportBookmarks\":{\"type\":\"boolean\",\"value\":\"true\"}}");
    }
    /* A conversion owns its process and profile. Skip LibreOffice global teardown. */
    _exit(saved ? 0 : 1);
}
