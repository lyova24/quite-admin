/* Encode preformatted XLSX rows. Python checks export limits and owns the ZIP. */
#define Py_LIMITED_API 0x030b0000
#include <Python.h>
#include <string.h>

typedef struct {
    char *data;
    Py_ssize_t size;
    Py_ssize_t capacity;
} Buffer;

static int append(Buffer *out, const char *data, Py_ssize_t length)
{
    if (length > out->capacity - out->size) {
        if (length > PY_SSIZE_T_MAX - out->size) {
            PyErr_NoMemory();
            return -1;
        }
        Py_ssize_t needed = out->size + length;
        Py_ssize_t capacity = out->capacity ? out->capacity : 4096;
        while (capacity < needed) {
            capacity = capacity > PY_SSIZE_T_MAX / 2 ? needed : capacity * 2;
        }
        char *larger = PyMem_Realloc(out->data, (size_t)capacity);
        if (!larger) {
            PyErr_NoMemory();
            return -1;
        }
        out->data = larger;
        out->capacity = capacity;
    }
    memcpy(out->data + out->size, data, (size_t)length);
    out->size += length;
    return 0;
}

#define LITERAL(out, text) append(out, text, sizeof(text) - 1)

/* UTF-8 keeps ASCII delimiters distinct from all multibyte sequences. Copy
 * untouched spans together, including any text after an embedded NUL. */
static int escape_text(Buffer *out, const char *text, Py_ssize_t length)
{
    Py_ssize_t start = 0;
    for (Py_ssize_t i = 0; i < length; i++) {
        unsigned char ch = (unsigned char)text[i];
        if (ch == 0xef) {
            /* Only U+FFFE and U+FFFF are forbidden here. */
            if (length - i < 3 || (unsigned char)text[i + 1] != 0xbf ||
                (unsigned char)text[i + 2] < 0xbe) {
                continue;
            }
        } else if (ch != '&' && ch != '<' && ch != '>' &&
                   (ch >= 32 || ch == '\t' || ch == '\n' || ch == '\r')) {
            continue;
        }
        if (i > start && append(out, text + start, i - start)) {
            return -1;
        }
        switch (ch) {
            case '&': if (LITERAL(out, "&amp;")) return -1; break;
            case '<': if (LITERAL(out, "&lt;")) return -1; break;
            case '>': if (LITERAL(out, "&gt;")) return -1; break;
            case 0xef: i += 2; break;
            default: break;  /* Drop forbidden control characters. */
        }
        start = i + 1;
    }
    return start == length ? 0 : append(out, text + start, length - start);
}

static int write_cell(Buffer *out, PyObject *value)
{
    if (LITERAL(out, "<c t=\"inlineStr\"><is><t xml:space=\"preserve\">")) {
        return -1;
    }
    Py_ssize_t start = out->size;
    if (value != Py_None) {
        if (!PyUnicode_Check(value)) {
            PyErr_SetString(PyExc_TypeError, "Expected a string or None");
            return -1;
        }
        Py_ssize_t length;
        const char *text = PyUnicode_AsUTF8AndSize(value, &length);
        if (!text || escape_text(out, text, length)) {
            return -1;
        }
    }
    if (out->size == start) {
        out->size--;  /* Replace '>' with ' />' for empty or fully filtered text. */
        return LITERAL(out, " /></is></c>");
    }
    return LITERAL(out, "</t></is></c>");
}

static int write_row(Buffer *out, PyObject *row)
{
    if (!PyList_Check(row) && !PyTuple_Check(row)) {
        PyErr_SetString(PyExc_TypeError, "Expected a list or tuple of cells");
        return -1;
    }
    Py_ssize_t count = PySequence_Size(row);
    if (count < 0) return -1;
    if (count == 0) return LITERAL(out, "<row />");
    if (LITERAL(out, "<row>")) return -1;
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *value = PySequence_GetItem(row, i);
        if (!value) return -1;
        int status = write_cell(out, value);
        Py_DECREF(value);
        if (status) return -1;
    }
    return LITERAL(out, "</row>");
}

static PyObject *encode_xlsx_rows(PyObject *self, PyObject *batch)
{
    (void)self;
    if (!PyList_Check(batch)) {
        PyErr_SetString(PyExc_TypeError, "Expected a list of rows");
        return NULL;
    }
    Buffer out = {0};
    PyObject *result = NULL;
    Py_ssize_t count = PyList_Size(batch);
    for (Py_ssize_t i = 0; i < count; i++) {
        PyObject *row = PyList_GetItem(batch, i);
        if (!row) goto done;
        Py_INCREF(row);
        int status = write_row(&out, row);
        Py_DECREF(row);
        if (status) goto done;
    }
    result = PyBytes_FromStringAndSize(out.data, out.size);
done:
    PyMem_Free(out.data);
    return result;
}

PyObject *write_csv_rows(PyObject *self, PyObject *args);

static PyMethodDef methods[] = {
    {"write_csv_rows", write_csv_rows, METH_VARARGS, "Write UTF-8 CSV rows in bounded chunks."},
    {"encode_xlsx_rows", encode_xlsx_rows, METH_O, "Encode a batch of worksheet rows as UTF-8 XML."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_speedups", NULL, 0, methods, NULL, NULL, NULL, NULL
};

PyMODINIT_FUNC PyInit__speedups(void)
{
    return PyModule_Create(&module);
}
