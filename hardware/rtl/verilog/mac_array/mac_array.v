module mac_array #(
    parameter ROWS = 4, COLS = 4, BROADCAST_PIPE = 1, INPUT_PIPE = 1, READ_PIPE = 1
) (
    clk, rst_n, i_a_raw, i_b_raw, i_fmt_a, i_fmt_b, i_mx, i_scale_a, i_scale_b,
    i_ctx, i_first, i_last, i_valid, o_ctx_free, o_ctx_done, o_pipe_empty,
    i_result_ctx, i_result_row, i_result_release, o_result_valid,
    o_row_state0, o_row_state1, o_result_mode, o_result_mx
);
    function integer row_index_width;
        input integer count;
        integer remaining;
        begin
            row_index_width = 1;
            for (remaining = (count - 1) >> 1; remaining > 0; remaining = remaining >> 1)
                row_index_width = row_index_width + 1;
        end
    endfunction
    localparam ROW_IDX_W = row_index_width(ROWS);

    input clk, rst_n;
    input [ROWS*256-1:0] i_a_raw;
    input [COLS*256-1:0] i_b_raw;
    input [2:0] i_fmt_a, i_fmt_b;
    input i_mx;
    input [ROWS*16-1:0] i_scale_a;
    input [COLS*16-1:0] i_scale_b;
    input [1:0] i_ctx;
    input i_first, i_last, i_valid;
    output [2:0] o_ctx_free, o_ctx_done;
    output o_pipe_empty;
    input [1:0] i_result_ctx;
    input [ROW_IDX_W-1:0] i_result_row;
    input i_result_release;
    output o_result_valid;
    output [COLS*51-1:0] o_row_state0, o_row_state1;
    output [2:0] o_result_mode;
    output o_result_mx;

    reg [2:0] core_mode;
    always @* begin
        case (i_fmt_a)
            3'd0: core_mode = 3'd0;
            3'd1, 3'd2: core_mode = 3'd1;
            3'd3: core_mode = 3'd2;
            3'd4: core_mode = 3'd3;
            3'd5: core_mode = 3'd4;
            3'd6: core_mode = 3'd5;
            3'd7: core_mode = 3'd6;
            default: core_mode = 3'd0;
        endcase
    end
    wire [ROWS*256-1:0] in_a_raw;
    wire [COLS*256-1:0] in_b_raw;
    wire [2:0] in_fmt_a, in_fmt_b, in_mode;
    wire [1:0] in_ctx;
    wire in_valid, in_mx, in_first, in_last;
    wire [ROWS*16-1:0] in_scale_a;
    wire [COLS*16-1:0] in_scale_b;

    generate if (INPUT_PIPE == 1) begin : g_input_pipe
        reg valid;
        reg [ROWS*256-1:0] a_raw;
        reg [COLS*256-1:0] b_raw;
        reg [2:0] fmt_a, fmt_b;
        reg [7:0] meta;
        reg [ROWS*16-1:0] scale_a;
        reg [COLS*16-1:0] scale_b;
        always @(posedge clk or negedge rst_n) begin
            if (!rst_n) begin
                valid <= 1'b0;
                a_raw <= {ROWS*256{1'b0}};
                b_raw <= {COLS*256{1'b0}};
                {fmt_a, fmt_b, meta} <= 14'd0;
                scale_a <= {ROWS*16{1'b0}};
                scale_b <= {COLS*16{1'b0}};
            end else begin
                valid <= i_valid;
                if (i_valid) begin
                    a_raw <= i_a_raw;
                    b_raw <= i_b_raw;
                    {fmt_a, fmt_b, meta} <= {i_fmt_a, i_fmt_b, core_mode, i_mx, i_ctx, i_first, i_last};
                    scale_a <= i_scale_a;
                    scale_b <= i_scale_b;
                end
            end
        end
        assign in_valid = valid;
        assign in_a_raw = a_raw;
        assign in_b_raw = b_raw;
        assign {in_fmt_a, in_fmt_b, in_mode, in_mx, in_ctx, in_first, in_last} = {fmt_a, fmt_b, meta};
        assign in_scale_a = scale_a;
        assign in_scale_b = scale_b;
    end else begin : g_input_bypass
        assign in_valid = i_valid;
        assign in_a_raw = i_a_raw;
        assign in_b_raw = i_b_raw;
        assign {in_fmt_a, in_fmt_b, in_mode, in_mx, in_ctx, in_first, in_last}
            = {i_fmt_a, i_fmt_b, core_mode, i_mx, i_ctx, i_first, i_last};
        assign in_scale_a = i_scale_a;
        assign in_scale_b = i_scale_b;
    end endgenerate

    wire [ROWS*352-1:0] conv_a;
    wire [COLS*352-1:0] conv_b;

    reg conv_valid, conv_mx, conv_first, conv_last;
    reg [2:0] conv_mode;
    reg [1:0] conv_ctx;
    reg [ROWS*16-1:0] conv_scale_a;
    reg [COLS*16-1:0] conv_scale_b;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            conv_valid <= 1'b0;
            {conv_mode, conv_mx, conv_ctx, conv_first, conv_last} <= 8'd0;
            conv_scale_a <= {ROWS*16{1'b0}};
            conv_scale_b <= {COLS*16{1'b0}};
        end else begin
            conv_valid <= in_valid;
            if (in_valid) begin
                {conv_mode, conv_mx, conv_ctx, conv_first, conv_last}
                    <= {in_mode, in_mx, in_ctx, in_first, in_last};
                conv_scale_a <= in_scale_a;
                conv_scale_b <= in_scale_b;
            end
        end
    end

    wire bcast_valid, bcast_mx, bcast_first, bcast_last;
    wire [2:0] bcast_mode;
    wire [1:0] bcast_ctx;
    wire [ROWS*352-1:0] bcast_a;
    wire [COLS*352-1:0] bcast_b;
    wire [ROWS*16-1:0] bcast_scale_a;
    wire [COLS*16-1:0] bcast_scale_b;
    generate if (BROADCAST_PIPE == 1) begin : g_buffer
        reg valid;
        reg [7:0] meta;
        reg [ROWS*352-1:0] a_fields;
        reg [COLS*352-1:0] b_fields;
        reg [ROWS*16-1:0] scale_a;
        reg [COLS*16-1:0] scale_b;
        always @(posedge clk or negedge rst_n) begin
            if (!rst_n) begin
                valid <= 1'b0;
                meta <= 8'd0;
                a_fields <= {ROWS*352{1'b0}};
                b_fields <= {COLS*352{1'b0}};
                scale_a <= {ROWS*16{1'b0}};
                scale_b <= {COLS*16{1'b0}};
            end else begin
                valid <= conv_valid;
                if (conv_valid) begin
                    meta <= {conv_mode, conv_mx, conv_ctx, conv_first, conv_last};
                    a_fields <= conv_a;
                    b_fields <= conv_b;
                    scale_a <= conv_scale_a;
                    scale_b <= conv_scale_b;
                end
            end
        end
        assign bcast_valid = valid;
        assign {bcast_mode, bcast_mx, bcast_ctx, bcast_first, bcast_last} = meta;
        assign bcast_a = a_fields;
        assign bcast_b = b_fields;
        assign bcast_scale_a = scale_a;
        assign bcast_scale_b = scale_b;
    end else begin : g_bypass
        assign bcast_valid = conv_valid;
        assign {bcast_mode, bcast_mx, bcast_ctx, bcast_first, bcast_last}
            = {conv_mode, conv_mx, conv_ctx, conv_first, conv_last};
        assign bcast_a = conv_a;
        assign bcast_b = conv_b;
        assign bcast_scale_a = conv_scale_a;
        assign bcast_scale_b = conv_scale_b;
    end endgenerate

    wire [2:0] core_free [0:ROWS*COLS-1];
    wire [2:0] core_done [0:ROWS*COLS-1];
    wire core_empty [0:ROWS*COLS-1];
    wire core_result_valid [0:ROWS*COLS-1];
    wire [2:0] core_result_mode [0:ROWS*COLS-1];
    wire core_result_mx [0:ROWS*COLS-1];
    wire [ROWS*COLS*51-1:0] core_state0, core_state1;

    wire row_valid = i_result_row < ROWS;
    wire release_result = row_valid && i_result_release;
    assign o_ctx_done = core_done[0];
    assign o_pipe_empty = core_empty[0] && !(INPUT_PIPE && in_valid)
        && !conv_valid && !(BROADCAST_PIPE && bcast_valid);

    wire comb_result_valid = row_valid && core_result_valid[0];
    wire [2:0] comb_result_mode = comb_result_valid ? core_result_mode[0] : 3'd0;
    wire comb_result_mx = comb_result_valid && core_result_mx[0];
    wire [COLS*51-1:0] comb_row_state0, comb_row_state1;

    generate if (READ_PIPE == 1) begin : g_read_pipe
        reg r_result_valid, r_result_mx;
        reg [2:0] r_result_mode;
        reg [COLS*51-1:0] r_row_state0, r_row_state1;
        always @(posedge clk or negedge rst_n) begin
            if (!rst_n) begin
                {r_result_valid, r_result_mode, r_result_mx} <= 5'd0;
                r_row_state0 <= {COLS*51{1'b0}};
                r_row_state1 <= {COLS*51{1'b0}};
            end else begin
                r_result_valid <= comb_result_valid;
                // Capture before a same-edge release, then clear on the first invalid read.
                if (comb_result_valid || r_result_valid) begin
                    {r_result_mode, r_result_mx} <= {comb_result_mode, comb_result_mx};
                    r_row_state0 <= comb_row_state0;
                    r_row_state1 <= comb_row_state1;
                end
            end
        end
        assign o_result_valid = r_result_valid;
        assign o_result_mode = r_result_mode;
        assign o_result_mx = r_result_mx;
        assign o_row_state0 = r_row_state0;
        assign o_row_state1 = r_row_state1;
    end else begin : g_read_bypass
        assign o_result_valid = comb_result_valid;
        assign o_result_mode = comb_result_mode;
        assign o_result_mx = comb_result_mx;
        assign o_row_state0 = comb_row_state0;
        assign o_row_state1 = comb_row_state1;
    end endgenerate

    wire [ROWS-1:0] select_row;
    genvar r, c, j, k;
    generate
        for (k = 0; k < 3; k = k + 1) begin : g_context
            localparam [1:0] CTX = k;
            // A first occupies its slot at the array boundary, ahead of E0.
            assign o_ctx_free[k] = core_free[0][k]
                && !(INPUT_PIPE && in_valid && in_first && in_ctx == CTX)
                && !(conv_valid && conv_first && conv_ctx == CTX)
                && !(BROADCAST_PIPE && bcast_valid && bcast_first && bcast_ctx == CTX);
        end

        for (r = 0; r < ROWS; r = r + 1) begin : g_row
            assign select_row[r] = comb_result_valid && i_result_row == r;
            for (j = 0; j < 16; j = j + 1) begin : g_slot
                localparam RAW_LSB = r*256 + j*16;
                mac_input_convert convert (
                    .clk(clk), .rst_n(rst_n), .i_valid(in_valid), .i_fmt(in_fmt_a),
                    .i_raw(in_a_raw[RAW_LSB +: 16]), .o_valid(), .o_fields(conv_a[r*352+j*22 +: 22])
                );
            end
            for (c = 0; c < COLS; c = c + 1) begin : g_col
                localparam PE = r*COLS + c;
                mac_core core (
                    .clk(clk), .rst_n(rst_n),
                    .i_a_fields(bcast_a[r*352 +: 352]), .i_b_fields(bcast_b[c*352 +: 352]),
                    .i_mode(bcast_mode), .i_mx(bcast_mx),
                    .i_scale_a(bcast_scale_a[r*16 +: 16]), .i_scale_b(bcast_scale_b[c*16 +: 16]),
                    .i_ctx(bcast_ctx), .i_first(bcast_first), .i_last(bcast_last),
                    .i_valid(bcast_valid), .o_ctx_free(core_free[PE]), .o_ctx_done(core_done[PE]),
                    .i_result_ctx(i_result_ctx), .i_result_ready(release_result),
                    .o_result_valid(core_result_valid[PE]),
                    .o_state0(core_state0[PE*51 +: 51]), .o_state1(core_state1[PE*51 +: 51]),
                    .o_result_mode(core_result_mode[PE]),
                    .o_result_mx(core_result_mx[PE]), .o_pipe_empty(core_empty[PE])
                );
            end
        end

        for (c = 0; c < COLS; c = c + 1) begin : g_weight
            for (j = 0; j < 16; j = j + 1) begin : g_slot
                mac_input_convert convert (
                    .clk(clk), .rst_n(rst_n), .i_valid(in_valid), .i_fmt(in_fmt_b),
                    .i_raw(in_b_raw[c*256+j*16 +: 16]), .o_valid(),
                    .o_fields(conv_b[c*352+j*22 +: 22])
                );
            end
        end

        // Select the row per column with a shared decode from i_result_row.
        for (c = 0; c < COLS; c = c + 1) begin : g_read
            reg [50:0] state0, state1;
            integer row;
            always @* begin
                state0 = 51'd0;
                state1 = 51'd0;
                for (row = 0; row < ROWS; row = row + 1) begin
                    state0 = state0 | (core_state0[(row*COLS + c)*51 +: 51] & {51{select_row[row]}});
                    state1 = state1 | (core_state1[(row*COLS + c)*51 +: 51] & {51{select_row[row]}});
                end
            end
            assign comb_row_state0[c*51 +: 51] = state0;
            assign comb_row_state1[c*51 +: 51] = state1;
        end
    endgenerate
endmodule
