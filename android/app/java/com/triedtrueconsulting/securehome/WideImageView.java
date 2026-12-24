package com.triedtrueconsulting.securehome;

import android.content.Context;
import android.util.AttributeSet;
import android.widget.ImageView;

/** A picture that keeps a camera's 16:9 before it has loaded, so the page doesn't jump. */
public final class WideImageView extends ImageView {
    public WideImageView(Context context, AttributeSet attributes) {
        super(context, attributes);
    }

    @Override
    protected void onMeasure(int width, int height) {
        int wide = MeasureSpec.getSize(width);
        setMeasuredDimension(wide, wide * 9 / 16);
    }
}
