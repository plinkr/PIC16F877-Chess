// What the C code of translate.py needs. Only pic.c includes this file.
//
// While the translation runs, the registers of the core are here, and in local
// variables inside each function.
static int only_interpreter;
static struct {
    uint64_t cycles, end;
    uint32_t w, c, dc, z, status, rp, irp, fsr, pclath, pc;
} g;

#define LOAD()                                                                 \
    uint64_t cycles = g.cycles;                                                \
    uint32_t w = g.w, c = g.c, dc = g.dc, z = g.z, rp = g.rp, irp = g.irp,     \
             fsr = g.fsr, pclath = g.pclath, v, t;                             \
    (void)v, (void)t
#define RELOAD()                                                               \
    (cycles = g.cycles, w = g.w, c = g.c, dc = g.dc, z = g.z, rp = g.rp,       \
     irp = g.irp, fsr = g.fsr, pclath = g.pclath)
#define SAVE()                                                                 \
    (g.cycles = cycles, g.w = w, g.c = c, g.dc = dc, g.z = z, g.rp = rp,       \
     g.irp = irp, g.fsr = fsr, g.pclath = pclath)
// Back to run_translation(), through all the callers.
#define LEAVE(address)                                                         \
    do {                                                                       \
        SAVE();                                                                \
        g.pc = address;                                                        \
        return 0;                                                              \
    } while (0)
#define STOP_IF_LATE(address)                                                  \
    if (cycles >= g.end)                                                       \
    LEAVE(address)
#define STOP_IF_WAITING(address)                                               \
    if (activity != RUNNING)                                                   \
    LEAVE(address)
// If the translator does not know PCLATH, it assumes the page of the jump.
#define CHECK_PAGE(address, page)                                              \
    if ((pclath & 0x18) != (page)) {                                           \
        only_interpreter = 1;                                                  \
        LEAVE(address);                                                        \
    }
#define CALL(next, function)                                                   \
    s.stack[s.sp++ & 7] = next;                                                \
    SAVE();                                                                    \
    if (!function() || g.pc != (next))                                         \
        return 0;                                                              \
    RELOAD()
#define RETURN()                                                               \
    do {                                                                       \
        SAVE();                                                                \
        g.pc = s.stack[--s.sp & 7];                                            \
        return 1;                                                              \
    } while (0)
#define IS_RETLW(op) (((op) & 0x3C00) == 0x3400)
// A jump to an address of a table: a RETLW, except in a 'switch'.
#define COMPUTED(low)                                                          \
    do {                                                                       \
        uint32_t to = (pclath & 0x1F) << 8 | (low);                            \
        s.ram[PCL] = (uint8_t)to;                                              \
        if (!IS_RETLW(rom[to]))                                                \
            LEAVE(to);                                                         \
        w = rom[to] & 0xFF;                                                    \
        cycles += 2;                                                           \
        RETURN();                                                              \
    } while (0)
#define JUMP_TABLE(low)                                                        \
    (s.ram[PCL] = (uint8_t)(low), g.pc = (pclath & 0x1F) << 8 | (low))
// A call to a routine that only jumps to a table.
#define TABLE(next)                                                            \
    do {                                                                       \
        uint32_t to = (pclath & 0x1F) << 8 | w;                                \
        s.ram[PCL] = (uint8_t)to;                                              \
        s.stack[s.sp & 7] = next;                                              \
        cycles += 2;                                                           \
        if (!IS_RETLW(rom[to])) {                                              \
            s.sp++;                                                            \
            LEAVE(to);                                                         \
        }                                                                      \
        w = rom[to] & 0xFF;                                                    \
        cycles += 2;                                                           \
    } while (0)
#define ZERO(value)                                                            \
    ({                                                                         \
        uint32_t r = (value) & 255;                                            \
        z = !r;                                                                \
        r;                                                                     \
    })
#define ADD(to, a, b)                                                          \
    do {                                                                       \
        uint32_t x = a, y = b, sum = x + y;                                    \
        c = sum >> 8;                                                          \
        dc = ((x & 15) + (y & 15)) >> 4;                                       \
        to = ZERO(sum);                                                        \
    } while (0)
#define SUB(to, a, b)                                                          \
    do {                                                                       \
        uint32_t x = a, y = b;                                                 \
        c = x >= y;                                                            \
        dc = (x & 15) >= (y & 15);                                             \
        to = ZERO(x - y);                                                      \
    } while (0)
#define GET_STATUS() (c | dc << 1 | z << 2 | g.status | rp >> 2 | irp >> 1)
#define SET_STATUS(value)                                                      \
    do {                                                                       \
        uint32_t x = value;                                                    \
        c = x & 1;                                                             \
        dc = x >> 1 & 1;                                                       \
        z = x >> 2 & 1;                                                        \
        g.status = x & 0x18;                                                   \
        rp = (x & 0x60) << 2;                                                  \
        irp = (x & 0x80) << 1;                                                 \
    } while (0)
#define READ_REGISTER(a) (s.cycles = cycles, read_register(a))
#define WRITE_REGISTER(a, value)                                               \
    do {                                                                       \
        s.cycles = cycles;                                                     \
        if ((a) == EECON1)                                                     \
            write_eecon1((uint8_t)(value));                                    \
        else                                                                   \
            write_register(a, (uint8_t)(value));                               \
    } while (0)
// The registers of the core are not in ram[] now, so these are slower.
#define READ_ANY(f)                                                            \
    ({                                                                         \
        SAVE();                                                                \
        store();                                                               \
        uint32_t any = rd(f);                                                  \
        any;                                                                   \
    })
#define WRITE_ANY(f, value)                                                    \
    do {                                                                       \
        uint32_t x = value;                                                    \
        SAVE();                                                                \
        store();                                                               \
        wr(f, (uint8_t)x);                                                     \
        fetch();                                                               \
        RELOAD();                                                              \
    } while (0)
#define READ_INDF()                                                            \
    ({                                                                         \
        uint32_t a = fsr | irp;                                                \
        a >= 0x20 && (a & 0x7F) >= 0x0C ? s.ram[a] : READ_ANY(0);              \
    })
#define WRITE_INDF(value)                                                      \
    do {                                                                       \
        uint32_t a = fsr | irp;                                                \
        if (a >= 0x20 && (a & 0x7F) >= 0x10)                                   \
            s.ram[a] = (uint8_t)(value);                                       \
        else                                                                   \
            WRITE_ANY(0, value);                                               \
    } while (0)

// From the registers of the interpreter to the ones of the translation, and
// back.
static void fetch(void) {
    uint8_t status = ST;
    g.cycles = s.cycles;
    g.w = s.w;
    g.c = status & 1;
    g.dc = status >> 1 & 1;
    g.z = status >> 2 & 1;
    g.status = status & 0x18;
    g.rp = (uint32_t)(status & 0x60) << 2;
    g.irp = (uint32_t)(status & 0x80) << 1;
    g.fsr = s.ram[FSR];
    g.pclath = s.ram[PCLATH];
}

static void store(void) {
    s.cycles = g.cycles;
    s.w = (uint8_t)g.w;
    ST = (uint8_t)(g.c | g.dc << 1 | g.z << 2 | g.status | g.rp >> 2 |
                   g.irp >> 1);
    s.ram[FSR] = (uint8_t)g.fsr;
    s.ram[PCLATH] = (uint8_t)g.pclath;
}
