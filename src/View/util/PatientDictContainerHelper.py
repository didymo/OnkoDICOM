def get_dict_slice_to_uid(patient_dict_container):
    """
    This function swap the keys and values in
    dict_uid from patient dict container to create new dictionary for
    slice lookup.
    """
    return dict((v, k) for k, v in patient_dict_container.get("dict_uid").items())


def read_dicom_image_to_sitk(filepaths):
    """
    this function reads dicom image to sitk object
    :param filepaths: dictionary of filepaths in a dict container

    Returns: sitk object from filepaths
    """
    amount = len(filepaths)
    image_filepath_list = []

    for i in range(amount):
        try:
            image_filepath_list.append(filepaths[i])
        except KeyError:
            continue

    # Not sitk.ReadImage directly: it can lay the stack out the wrong way (#140). Imported here, not at the top:
    # src.Model.ImageLoading imports src.View.ImageLoader, which imports src.Model.ROI, which imports this module.
    from src.Model.ImageLoading import read_image_series_to_sitk

    return read_image_series_to_sitk(image_filepath_list)
