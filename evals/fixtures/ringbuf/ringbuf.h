#ifndef RINGBUF_H
#define RINGBUF_H

#include <stddef.h>
#include <stdint.h>

typedef struct {
    uint8_t *data;
    size_t cap;
    size_t head;
    size_t tail;
    size_t len;
} ringbuf_t;

void rb_init(ringbuf_t *rb, uint8_t *backing, size_t cap);
int rb_push(ringbuf_t *rb, uint8_t byte);
int rb_pop(ringbuf_t *rb, uint8_t *out);
size_t rb_len(const ringbuf_t *rb);

#endif
