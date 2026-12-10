#include <cstdio>
#include <cwchar>
#include <fcntl.h>
#include <io.h>
#include "libraw/libraw.h"

int wmain(int argc, wchar_t **argv)
{
    if (argc == 2 && std::wcscmp(argv[1], L"--version") == 0)
    {
        std::puts(LibRaw::version());
        return 0;
    }
    if (argc != 2)
        return 2;

    LibRaw raw;
    raw.imgdata.params.use_camera_wb = 1;
    raw.imgdata.params.output_color = 1;
    raw.imgdata.params.output_bps = 8;
    // Median-filter color differences after demosaicing and blend clipped highlights.
    raw.imgdata.params.med_passes = 2;
    raw.imgdata.params.highlight = 2;
    raw.imgdata.params.auto_bright_thr = 0.001f;
    int error = raw.open_file(argv[1]);
    if (!error)
        error = raw.unpack();
    if (!error)
        error = raw.dcraw_process();
    libraw_processed_image_t *image = error ? nullptr : raw.dcraw_make_mem_image(&error);
    if (!image || error || image->type != LIBRAW_IMAGE_BITMAP || image->colors != 3 || image->bits != 8)
    {
        std::fprintf(stderr, "LibRaw: %s\n", error ? libraw_strerror(error) : "unsupported RGB output");
        if (image)
            LibRaw::dcraw_clear_mem(image);
        return 1;
    }
    _setmode(_fileno(stdout), _O_BINARY);
    std::printf("P6\n%d %d\n255\n", image->width, image->height);
    bool written = std::fwrite(image->data, 1, image->data_size, stdout) == image->data_size;
    LibRaw::dcraw_clear_mem(image);
    return written && std::fflush(stdout) == 0 ? 0 : 1;
}
